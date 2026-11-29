"""
employmaxing/connectors/__init__.py - Connector Registry for Employmaxing V2.
"""

from employmaxing.connectors.ashby import AshbyConnector
from employmaxing.connectors.autodiscover import discover_employer_source
from employmaxing.connectors.base import ConnectorError, JobSourceConnector, TransportFn
from employmaxing.connectors.greenhouse import GreenhouseConnector
from employmaxing.connectors.jsonld import JsonLdJobPostingConnector, extract_jsonld_job_postings
from employmaxing.connectors.lever import LeverConnector

CONNECTOR_CLASSES: dict[str, type[JobSourceConnector]] = {
    "greenhouse": GreenhouseConnector,
    "lever": LeverConnector,
    "ashby": AshbyConnector,
    "jsonld": JsonLdJobPostingConnector,
}


def get_connector(source_type: str, transport: TransportFn | None = None) -> JobSourceConnector:
    cls = CONNECTOR_CLASSES.get((source_type or "").strip().lower())
    if not cls:
        raise ConnectorError("unsupported_source", f"Unsupported job source connector type: '{source_type}'.")
    return cls(transport=transport)


__all__ = [
    "AshbyConnector",
    "CONNECTOR_CLASSES",
    "ConnectorError",
    "GreenhouseConnector",
    "JobSourceConnector",
    "JsonLdJobPostingConnector",
    "LeverConnector",
    "discover_employer_source",
    "extract_jsonld_job_postings",
    "get_connector",
]
