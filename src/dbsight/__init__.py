"""dbsight: see your whole database as a graph and find what to optimize."""

__version__ = "0.2.0"
REPO_URL = "https://github.com/LdevM/dbsight"

from .analysis import Finding, Report, analyze
from .model import Column, ForeignKey, Index, Schema, Table

__all__ = ["Column", "Finding", "ForeignKey", "Index", "Report", "Schema", "Table", "__version__", "analyze"]
