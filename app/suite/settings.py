"""Suite settings and nonsecret debate defaults; credentials are file-backed."""

from pydantic import Field
from suite_common import SuiteSettings


class Settings(SuiteSettings):
    """Keep suite variable names and prefix app-specific options with AI_DEBATE_."""

    app_name: str = "ai-debate"
    app_version: str = "0.3.0"
    oidc_scopes: str = "openid profile email groups owg-models"
    default_priority: str = Field("normal", alias="AI_DEBATE_DEFAULT_PRIORITY")
    default_node: str | None = Field(None, alias="AI_DEBATE_DEFAULT_NODE")
