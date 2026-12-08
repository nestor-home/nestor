"""Doubles and contract suites for the cognition module."""

from nestor.testing.cognition.delegation import (
    ExecutorContract,
    FakeRemote,
    RemoteExecutorContract,
    RemoteRun,
    ScriptedExecutor,
    ScriptedRemoteExecutor,
    turn_ended,
)
from nestor.testing.cognition.embedding import ConceptEmbedder, EmbeddingModelContract, VectorIndexContract
from nestor.testing.cognition.images import ImageModelContract, ScriptedImages
from nestor.testing.cognition.model import LanguageModelContract, ScriptedModel

__all__ = [
    "ConceptEmbedder",
    "EmbeddingModelContract",
    "ExecutorContract",
    "FakeRemote",
    "ImageModelContract",
    "LanguageModelContract",
    "RemoteExecutorContract",
    "RemoteRun",
    "ScriptedExecutor",
    "ScriptedImages",
    "ScriptedModel",
    "ScriptedRemoteExecutor",
    "VectorIndexContract",
    "turn_ended",
]
