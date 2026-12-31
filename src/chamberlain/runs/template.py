"""The editable guide for an agent-written daily report."""

from functools import cache
from importlib import resources
from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, ValidationError

from chamberlain.dataroot import REPORT_TEMPLATE_FILE
from chamberlain.schema.base import Model

TEMPLATE_MAX_BYTES = 40_000


class ReportGuide(Model):
    version: Literal[2] = 2
    title: str = Field(default="Mail check {date}", min_length=1, max_length=120)
    guide: str = Field(min_length=1, max_length=4000, pattern=r"\S")


def private_path(data_root: Path) -> Path:
    return data_root / "config" / REPORT_TEMPLATE_FILE


def parse_template(text: str) -> ReportGuide:
    """The guide in `text`, or a ValueError saying what is wrong with it."""
    try:
        return ReportGuide.model_validate(yaml.safe_load(text))
    except (yaml.YAMLError, ValidationError) as error:
        raise ValueError(str(error).splitlines()[0][:160]) from error


def shipped_text() -> str:
    return resources.files("chamberlain.runs").joinpath("report_default.yaml").read_text("utf-8")


@cache
def default_template() -> ReportGuide:
    """The packaged guide, read once: the model is frozen, so callers share it."""
    return parse_template(shipped_text())


def load_template(data_root: Path) -> tuple[ReportGuide, str | None]:
    """`(guide, problem)`: the owner's guide when it is valid, else the standard one."""
    path = private_path(data_root)
    if not path.is_file():
        return default_template(), None
    try:
        if path.stat().st_size > TEMPLATE_MAX_BYTES:
            raise ValueError("the file is too large")
        return parse_template(path.read_text(encoding="utf-8-sig")), None
    except (OSError, ValueError) as error:
        return default_template(), f"The private report layout could not be used ({error})."
