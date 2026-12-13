"""Treina o juiz com as melhores experiências e só troca o juiz em uso por um que passe no golden set."""

import threading
from contextlib import suppress
from pathlib import Path

import dspy
import dspy.teleprompt

from src.config import JUDGE_PATH, MODELS_DIR, get_drift_thresholds
from src.drift.cache import load_drift_cache, save_drift_cache
from src.drift.exceptions import DriftMeasurementError
from src.drift.gate import avaliar_candidato
from src.drift.golden import GoldenSet
from src.drift.metrics import medir_drift
from src.drift.models import DriftReport, DriftThresholds
from src.drift.runner import JudgeProbeRunner
from src.experience_store import SqliteExperienceStore
from src.infrastructure.dspy_impl import DEFAULT_RULES, JudgeModule

_MIPRO = ("MIPROv2", {"auto": "light"})
_RANDOM_SEARCH = (
    "BootstrapFewShotWithRandomSearch",
    {"max_bootstrapped_demos": 3, "max_labeled_demos": 0, "num_candidate_sets": 4},
)
_OPTIMIZERS = {  # nome pedido: (classe de dspy.teleprompt, parâmetros)
    "gepa": ("GEPA", {"auto": "light"}),
    "mipro": _MIPRO,
    "miprov2": _MIPRO,
    "bootstrap_rs": _RANDOM_SEARCH,
    "bootstrapfewshotwithrandomsearch": _RANDOM_SEARCH,
    "random_search": _RANDOM_SEARCH,
}

_compile_lock = threading.Lock()


def _build_trainset(store: SqliteExperienceStore, min_reward: float) -> list[dspy.Example]:
    return [
        dspy.Example(
            skill_original=exp.parent_instruction, skill_otimizada=exp.instruction, regras_adicionais=DEFAULT_RULES
        ).with_inputs("skill_original", "skill_otimizada", "regras_adicionais")
        for exp in store.experiences
        if exp.absolute_reward >= min_reward and exp.instruction and exp.parent_instruction
    ]


def _quality_metric(example, pred, trace=None) -> bool:
    """A avaliação serve de exemplo: aprovou a skill, com até 3 defeitos e um feedback de verdade."""
    return (
        bool(pred.manteve_regras_criticas)
        and len(pred.defeitos_encontrados or []) <= 3
        and len((pred.feedback_detalhado or "").strip()) >= 5
    )


def _compile(judge: JudgeModule, optimizer: str, options: dict, trainset: list, candidate_path: Path) -> JudgeModule:
    print(f"Iniciando compilação (Teleprompting) via {optimizer}...")
    teleprompter = getattr(dspy.teleprompt, optimizer)(metric=_quality_metric, **options)
    compiled = teleprompter.compile(judge, trainset=trainset)
    compiled.save(str(candidate_path))
    return compiled


def _approves(judge: JudgeModule, example: dspy.Example) -> bool:
    try:
        return _quality_metric(example, judge(**example.inputs()))
    except Exception:
        return False


def _run_teleprompt(trainset: list, candidate_path: Path, optimizer_type: str = "bootstrap") -> None:
    """Salva em ``candidate_path`` um juiz treinado com o otimizador pedido ou, se ele falhar, com o BootstrapFewShot."""
    judge = JudgeModule()
    trained = False
    if optimizer_type.lower() in _OPTIMIZERS:
        optimizer, options = _OPTIMIZERS[optimizer_type.lower()]
        try:
            _compile(judge, optimizer, options, trainset, candidate_path)
            trained = True  # a taxa de sucesso abaixo é a do juiz sem treino
        except Exception as e:
            print(f"[!] Fallback para BootstrapFewShot devido a erro ou indisponibilidade em {optimizer}: {e}")
    if not trained:
        options = {"max_bootstrapped_demos": 3, "max_labeled_demos": 0}
        judge = _compile(judge, "BootstrapFewShot", options, trainset, candidate_path)

    passed = sum(_approves(judge, example) for example in trainset)
    print(f"[*] Taxa de sucesso de compilação: {passed}/{len(trainset)} ({passed / len(trainset):.1%})")


def _measure_drift(
    candidate_path: Path, golden: GoldenSet, repetitions: int, thresholds: DriftThresholds
) -> DriftReport:
    return medir_drift(JudgeProbeRunner("candidato", candidate_path), golden, repetitions, thresholds)


def _measure_current(
    out_path: Path, golden: GoldenSet, repetitions: int, thresholds: DriftThresholds
) -> DriftReport | None:
    """A medição do juiz em uso: a guardada ou uma nova. ``None`` se não der para medir."""
    runner = JudgeProbeRunner("atual", out_path if out_path.exists() else None)
    try:
        return medir_drift(runner, golden, repetitions, thresholds)
    except DriftMeasurementError as e:
        print(f"[!] Não foi possível medir o juiz atual ({e}); usando floors absolutos.")
        return None


def _persist_candidate(candidate_path: Path, out_path: Path, report: DriftReport) -> None:
    """Troca o juiz em uso pelo candidato e guarda uma cópia do anterior."""
    if out_path.exists():
        out_path.replace(out_path.with_name(f"{out_path.name}.bak"))
    candidate_path.replace(out_path)
    save_drift_cache(report)


def _compare_with_current(candidate_path: Path, out_path: Path, golden: GoldenSet) -> str:
    limits = get_drift_thresholds()
    repetitions = limits.pop("repetitions")
    thresholds = DriftThresholds(**limits)
    report = _measure_drift(candidate_path, golden, repetitions, thresholds)
    current = load_drift_cache() or _measure_current(out_path, golden, repetitions, thresholds)
    decision = avaliar_candidato(report, current, thresholds)
    if not decision.accept:
        print(f"[!] PORTÃO REJEITOU candidato: {decision.reason}")
        return "drift_rejected"
    _persist_candidate(candidate_path, out_path, report)
    print(f"[*] Modelo avaliador recompilado, validado e salvo em: {out_path}")
    print(f"    Drift do novo juiz: spearman={report.spearman_composite:.3f} offset={report.offset_scale:.2f}")
    return "compiled"


def _evaluate_drift_gate(candidate_path: Path, out_path: Path) -> str:
    """Mede o candidato e troca o juiz em uso, ou apaga o candidato e mantém o juiz.

    Sem golden set ou sem medição, o candidato também é recusado: um juiz treinado com textos do próprio programa
    e aceito sem conferência daria notas enviesadas às próximas skills, que treinariam o juiz seguinte."""
    golden = GoldenSet()
    if golden.is_empty():
        print(
            "\n" + "=" * 72 + "\n"
            "❌ PORTÃO DE DRIFT: CANDIDATO DESCARTADO (fail-closed)\n"
            "   Golden set ausente ou vazio. O candidato NÃO foi persistido.\n"
            "   Juíz anterior preservado para evitar model collapse.\n"
            "   AÇÃO NECESSÁRIA: crie o golden set antes de treinar o avaliador.\n"
            "   Use: POST /api/generate-golden ou edite manualmente\n"
            "   src/outputs/golden/golden_set.json\n"
            + "=" * 72 + "\n"
        )
        status = "golden_required"
    else:
        try:
            status = _compare_with_current(candidate_path, out_path, golden)
        except DriftMeasurementError as e:
            print(f"[!] Erro de medição de drift ({e}). Fail-closed: candidato descartado.")
            status = "measurement_error"
    if status != "compiled":
        with suppress(OSError):
            candidate_path.unlink(missing_ok=True)
    return status


def compilar_avaliador(min_reward: float = 0.8, optimizer_type: str = "bootstrap") -> str:
    """Treina um juiz novo. Devolve "compiled", "no_data", "drift_rejected", "measurement_error" ou "golden_required"."""
    if not _compile_lock.acquire(blocking=False):
        print("[!] Uma compilação do avaliador já está em andamento. Ignorando esta solicitação.")
        return "no_data"
    try:
        trainset = _build_trainset(SqliteExperienceStore(), min_reward)
        if not trainset:
            print("Nenhuma experiência de alta qualidade (com instrução) encontrada para compilação.")
            return "no_data"
        print(f"Encontradas {len(trainset)} experiências excelentes para o dataset.")

        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        candidate_path = JUDGE_PATH.with_suffix(".candidate.json")
        _run_teleprompt(trainset, candidate_path, optimizer_type=optimizer_type)
        return _evaluate_drift_gate(candidate_path, JUDGE_PATH)
    finally:
        _compile_lock.release()
