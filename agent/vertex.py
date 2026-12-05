"""Shared model configuration for the ChatBI agents that use Vertex AI."""

import os

from agents import ModelSettings

VERTEX_MODEL = "vertex_ai/gemini-3.5-flash"


def vertex_model():
    from agents.extensions.models.litellm_model import LitellmModel

    return LitellmModel(model=VERTEX_MODEL)


def vertex_model_settings(*, timeout: int = 45) -> ModelSettings:
    project = os.environ.get("VERTEXAI_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT")
    args = {"vertex_location": os.environ.get("VERTEXAI_LOCATION", "global"), "timeout": timeout}
    if project:
        args["vertex_project"] = project
    return ModelSettings(extra_args=args)


def configure_vertex_cli() -> None:
    """Keep CLI stdout reserved for the application's JSON result."""
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm

    litellm.suppress_debug_info = True
