"""Catálogo das estratégias de mutação: as que vêm com o programa e as que o modelo descobre durante um job."""

import json
import os
from pathlib import Path

STRATEGIES_DIR = Path("src/outputs/strategies")
DISCOVER = "__DISCOVER__"  # pede ao modelo uma estratégia nova
_COMPOSITE = "composite:"

# Chave, nome e o que a estratégia pede ao modelo, na ordem em que entram no catálogo.
_SEEDS = (
    (
        "mutador_cognitivo",
        "Mutador Cognitivo",
        "Aplique derivação lógica estruturada obrigatória. "
        "Antes de reescrever, derive explicitamente: "
        "(1) Premissas — o que o feedback revela sobre a instrução atual; "
        "(2) Deduções — implicações lógicas sobre o que precisa mudar; "
        "(3) Conclusão — a regra arquitetural que a nova instrução deve implementar. "
        "A nova instrução DEVE conter as seções ## Raciocínio, ## Regras, ## Conclusão.",
    ),
    (
        "compressao_formalizacao",
        "Compressão e Formalização",
        "Comprima o prompt removendo redundâncias, padronizando a estrutura "
        "(títulos, listas, negrito) e mantendo toda a capacidade funcional sem perda semântica. "
        "Reduza repetições verbosas, consolide regras duplicadas, normalize a formatação "
        "para markdown e preserve cada regra comportamental e restrição.",
    ),
    (
        "enriquecimento_exemplos",
        "Enriquecimento com Exemplos",
        "Enriqueça o prompt com exemplos práticos e contraexemplos que contextualizem "
        "casos de uso e limitações do sistema. Adicione exemplos concretos para cada regra, "
        "forneça contraexemplos (o que NÃO fazer) e NÃO remova nenhuma regra existente.",
    ),
    (
        "reorganizacao_falha",
        "Reorganização por Prioridade de Falha",
        "Reorganize o conteúdo do prompt com base na prioridade de falha — coloque "
        "regras e diretrizes que resolvem os erros mais frequentes no início do texto. "
        "Dados de erro serão injetados junto com este prompt. Reordene as seções de modo "
        "que as regras mais críticas e mais frequentemente falhantes venham primeiro.",
    ),
    (
        "preservacao_blocos",
        "Preservação Seletiva de Blocos",
        "Preserve blocos de raciocínio que demonstraram eficácia na resolução de casos "
        "ambíguos. Mantenha intactos certos blocos durante a reescrita. Blocos eficazes "
        "serão fornecidos junto com este prompt.",
    ),
    (
        "variacao_tom",
        "Variação de Tom e Registro",
        "Ajuste o tom e o registro linguístico do prompt sem alterar seu conteúdo semântico. "
        "Varie a formalidade (técnico vs. coloquial), a voz (ativa vs. passiva), e o nível "
        "de detalhe narrativo. Reformule as regras preservando exatamente o mesmo conjunto "
        "de instruções comportamentais, apenas mudando como são expressas. "
        "NÃO remova nenhuma regra; apenas reescreva o estilo.",
    ),
    (
        "reestruturacao_formato",
        "Reestruturação de Formato",
        "Reestruture o formato do prompt sem alterar seu significado. Converta listas em "
        "prosa ou vice-versa, modularize em subseções com cabeçalhos, reorganize os blocos "
        "em unidades semanticamente coesas, e alterne entre estilos de apresentação "
        "(tabelas, bullets, parágrafos). Preserve todas as regras e restrições, apenas "
        "mude a estrutura de apresentação do texto.",
    ),
    (
        "especificacao_contexto",
        "Especificação de Contexto de Uso",
        "Enriqueça o prompt explicitando o contexto de uso: pré-condições que devem ser "
        "verdadeiras antes de aplicar a skill, restrições de domínio (quando a skill NÃO "
        "se aplica), exceções e casos de borda que requerem tratamento especial. Adicione "
        "uma seção de contexto de uso sem remover regras existentes. Especifique quando e "
        "onde a skill deve ser invocada e sob quais hipóteses.",
    ),
)


class StrategyRegistry:
    def __init__(self) -> None:
        self.set_job_id(None)

    def set_job_id(self, job_id: str | None) -> None:
        """Passa a usar o catálogo só deste job; sem job, o catálogo comum."""
        self.job_id = job_id
        self.strategies: dict[str, dict[str, str]] = {}
        self._load()
        self._add_seeds()

    def _store_path(self) -> Path:
        STRATEGIES_DIR.mkdir(parents=True, exist_ok=True)
        suffix = f"_{self.job_id}" if self.job_id else ""
        return STRATEGIES_DIR / f"discovered_strategies{suffix}.json"

    def _load(self) -> None:
        """Lê o arquivo; de duas estratégias com o mesmo nome, fica a primeira."""
        try:
            saved = json.loads(self._store_path().read_text(encoding="utf-8"))
            first_keys: dict[str, str] = {}
            for key, entry in saved.items():
                first_keys.setdefault(entry.get("name", ""), key)
        except Exception:
            return  # sem arquivo, ou arquivo estragado: começa do zero
        self.strategies = {key: saved[key] for key in first_keys.values()}
        if len(self.strategies) < len(saved):
            self.save()

    def save(self) -> None:
        path = self._store_path()
        temp_path = path.with_suffix(".tmp")
        try:
            temp_path.write_text(json.dumps(self.strategies, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp_path, path)
        except OSError:
            pass  # o catálogo em memória continua valendo

    def _add_seeds(self) -> None:
        for key, name, prompt in _SEEDS:
            if key not in self.strategies:
                self.add_strategy(key, name, prompt)

    def add_strategy(self, key: str, name: str, prompt: str) -> str | None:
        """Guarda a estratégia. Se já existe uma com o mesmo nome, devolve a chave dela e não guarda nada."""
        for existing_key, strategy in self.strategies.items():
            if strategy["name"] == name:
                return existing_key
        self.strategies[key] = {"name": name, "prompt": prompt}
        self.save()
        return None

    def get_prompt(self, key: str) -> str:
        if key.startswith(_COMPOSITE) and key not in self.strategies:
            prompts = map(self.get_prompt, key.removeprefix(_COMPOSITE).split("+"))
            return "\n\n--- PRÓXIMA ESTRATÉGIA ---\n\n".join(filter(None, prompts))
        return self.strategies.get(key, {}).get("prompt", "")

    def get_name(self, key: str) -> str:
        if key == DISCOVER:
            return "Descoberta Autônoma de Reflexo (Tabula Rasa)"
        if key.startswith(_COMPOSITE) and key not in self.strategies:
            return "Composição: " + " + ".join(map(self.get_name, key.removeprefix(_COMPOSITE).split("+")))
        return self.strategies.get(key, {}).get("name", key)

    @staticmethod
    def get_composite_key(strategy_keys: list[str]) -> str:
        return _COMPOSITE + "+".join(strategy_keys)

    def get_all_keys(self) -> list[str]:
        return list(self.strategies)


registry = StrategyRegistry()  # o catálogo comum, sem job
