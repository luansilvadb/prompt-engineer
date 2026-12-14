"""Golden set: probes com notas conferidas, que medem o juiz e nunca entram no treino dele."""

import json
import os
import shutil
import sys
from pathlib import Path

from loguru import logger

from src.drift.models import GoldenProbe, ProbeExpectation

GOLDEN_DIR = Path("src/outputs/golden")


class GoldenSet:
    """O programa só lê o golden set. Sem o arquivo, ou com ele ilegível, ``probes`` fica vazia."""

    def __init__(self) -> None:
        self.version = ""
        self.probes: list[GoldenProbe] = []
        self._load()

    def is_empty(self) -> bool:
        return not self.probes

    def _load(self) -> None:
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        path = GOLDEN_DIR / "golden_set.json"
        if not path.exists():
            path = self._restore_frozen_golden(path)
        if not path.exists():
            logger.warning("[!] Golden set ausente em {}. Portão operará em fail-open.", path)
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.version = data.get("version", "")
            self.probes = [self._parse_probe(probe) for probe in data.get("probes", [])]
            logger.info("[*] Golden set v{} carregado: {} probes.", self.version, len(self.probes))
            self._validate_circular_contamination()
        except json.JSONDecodeError as e:
            logger.warning(
                "[!] Golden set com JSON inválido em {}: {} (linha {}, coluna {}). "
                "Verifique se o arquivo usa aspas duplas e não contém caracteres inválidos. "
                "Operando sem âncora.",
                path, e.msg, e.lineno, e.colno,
            )
        except Exception as e:
            logger.error("[!] Erro ao carregar golden set em {}: {}. Operando sem âncora.", path, e)
            self.probes = []

    @staticmethod
    def _restore_frozen_golden(path: Path) -> Path:
        """No executável, copia o golden set embutido. Se a cópia falhar, usa o embutido direto."""
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            frozen_path = Path(sys._MEIPASS) / "src" / "outputs" / "golden" / "golden_set.json"
            if frozen_path.exists():
                try:
                    shutil.copy2(frozen_path, path)
                    logger.info("[+] Golden set padão restaurado localmente com sucesso em {}", path)
                except Exception as e:
                    logger.warning("[!] Falha ao criar golden set localmente: {}. Usando do executável diretamente.", e)
                    return frozen_path
        return path

    @staticmethod
    def _parse_probe(data: dict) -> GoldenProbe:
        return GoldenProbe(
            expected=ProbeExpectation(**data["expected"]),
            id=data["id"],
            skill_original=data["skill_original"],
            skill_otimizada=data["skill_otimizada"],
            regras_adicionais=data.get("regras_adicionais", ""),
            expected_rank_band=data["expected_rank_band"],
            verifier=data.get("verifier", ""),
            category=data.get("category", "general"),
            generator_model=data.get("generator_model", ""),
            verification_hints=data.get("verification_hints") or [],
        )

    def _validate_circular_contamination(self) -> None:
        """Avisa quando um probe foi escrito pelo modelo que vai julgá-lo: ele tende a aprovar o próprio texto."""
        judge_model = os.environ.get("MODEL_NAME", "unknown")
        for probe in self.probes:
            author = probe.generator_model
            if not author or author.startswith("human-curated"):
                continue
            if author == judge_model:
                logger.warning(
                    "[!] A2 — CONTAMINAÇÃO CIRCULAR: probe {} foi gerado por {}, "
                    "mesmo modelo do juiz atual ({}). Métricas de drift podem ser "
                    "superestimadas (viés de autoavaliação). Considere regenerar com outro modelo.",
                    probe.id, author, judge_model,
                )
            else:
                logger.info(
                    "[*] A2 — OK: probe {} usa generator_model={}, juiz atual={}.", probe.id, author, judge_model
                )
