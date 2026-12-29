from pydantic import AliasPath, BaseModel, ConfigDict, Field, field_validator


class PullRequestEvent(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    repo_full_name: str = Field(
        validation_alias=AliasPath("repository", "full_name"),
        pattern=r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+$",
        max_length=256,
    )
    action: str
    pr_number: int = Field(validation_alias="number", gt=0, le=2**31 - 1)
    head_sha: str = Field(
        validation_alias=AliasPath("pull_request", "head", "sha"),
        pattern=r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$",
    )
    installation_id: int = Field(
        validation_alias=AliasPath("installation", "id"), gt=0, le=2**63 - 1
    )

    @field_validator("repo_full_name")
    @classmethod
    def valid_name(cls, name: str) -> str:
        if name.split("/")[1] in {".", ".."}:
            raise ValueError("Invalid repository")
        return name
