from pydantic import BaseModel, ConfigDict


class Strict(BaseModel):
    """Base for all contract models: unknown fields are an error, not silently dropped."""

    model_config = ConfigDict(extra="forbid")
