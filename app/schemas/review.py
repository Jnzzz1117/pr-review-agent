from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Severity = Literal["blocker", "major", "minor"]
Category = Literal["bug", "security", "style", "maintainability", "tests", "performance", "other"]
PathName = Annotated[
    str, StringConstraints(min_length=1, max_length=512, pattern=r"^[^\x00\r\n]+$")
]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class ChangedFile(StrictModel):
    filename: PathName
    status: Literal["added", "modified", "renamed", "removed", "deleted"]
    patch: str
    content: str

    @property
    def reviewable(self) -> bool:
        return self.status not in {"removed", "deleted"} and self.filename.endswith(".py")


class Fixture(StrictModel):
    repo_full_name: str = Field(max_length=256, pattern=r"^[\w.-]+/[\w.-]+$")
    pr_number: int = Field(gt=0, le=2**31 - 1)
    head_sha: str = Field(pattern=r"^[0-9a-fA-F]{7,64}$")
    title: str = Field(min_length=1)
    files: list[ChangedFile]
    readme: str = ""
    commit_message: str = ""

    @model_validator(mode="after")
    def unique_paths(self):
        if len({file.filename for file in self.files}) != len(self.files):
            raise ValueError("duplicate file path")
        return self


class ModelFinding(StrictModel):
    file_path: PathName
    line: int = Field(gt=0, le=2**31 - 1)
    severity: Severity
    category: Category
    title: str = Field(min_length=1, max_length=256, pattern=r"\S")
    body: Description
    suggestion: Description
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)


class Finding(ModelFinding):
    source: Literal["static", "llm"]
    in_diff: bool = False
