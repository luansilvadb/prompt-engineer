
from pydantic import BaseModel


class OtimizacaoRequestDTO(BaseModel):
    skillOriginal: str
    modelName: str | None = None
    modelPrefix: str | None = None
    apiBase: str | None = None
    apiKey: str | None = None
    regrasAdicionais: list[str] | None = None

class ConfigRequestDTO(BaseModel):
    modelName: str | None = None
    modelPrefix: str | None = None
    apiBase: str | None = None
    apiKey: str | None = None

class ConfigResponseDTO(BaseModel):
    modelName: str
    modelPrefix: str
    apiBase: str
    hasApiKey: bool

class CompileRequestDTO(BaseModel):
    optimizerType: str | None = "bootstrap"
    minReward: float | None = 0.8

class AuditRequestDTO(BaseModel):
    skillText: str

