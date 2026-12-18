"""AI-система анализа переписок для команды `.history` (SaveMod).

Пакет не зависит от aiogram и саму сеть не вызывает: провайдер ИИ
передаётся снаружи как async-функция ask(prompt, **kwargs) -> (answer, error).
"""

from .provider import AIClient, ProviderUnavailable, extract_json
from .store import AnalysisStore
from .core import HistoryDataset, normalize_messages
from .analyzer import HistoryAnalyzer, AnalysisCancelled
from .system import HistoryCommandHandler, MODES

__all__ = [
    "AIClient", "ProviderUnavailable", "extract_json",
    "AnalysisStore", "HistoryDataset", "normalize_messages",
    "HistoryAnalyzer", "AnalysisCancelled", "HistoryCommandHandler", "MODES",
]
