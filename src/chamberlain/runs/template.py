"""The editable guide for an agent-written report and the legacy slot layout (06-memory.md)."""

from functools import cache
from importlib import resources
from pathlib import Path
from typing import Literal, cast

import yaml
from pydantic import Field, ValidationError

from chamberlain.schema.base import Model

PRIVATE_NAME = "report-template.yaml"
HARNESS_SLOTS: tuple[str, ...] = (
    "waiting_for_you",
    "access_problems",
    "important_appointments",
    "permission_reviews",
    "verification",
)
TEMPLATE_MAX_BYTES = 40_000
ALWAYS_FIRST = "waiting_for_you"
"""The harness section every layout has, at the top unless the layout places it itself."""


class Slot(Model):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    by: Literal["harness", "agent"]
    heading: str = Field(min_length=1, max_length=120)
    style: Literal["plain", "red", "orange"] = "plain"
    mark: str = Field(default="", max_length=8)
    instructions: str = Field(default="", max_length=4000)


class ReportTemplate(Model):
    version: Literal[1] = 1
    title: str = Field(default="Mail check {date}", min_length=1, max_length=120)
    notes: str = Field(default="", max_length=4000)
    """Wording from the owner's old template that is for the writer, kept for the outline."""
    slots: tuple[Slot, ...] = Field(min_length=1, max_length=20)


class ReportGuide(Model):
    version: Literal[2] = 2
    title: str = Field(default="Mail check {date}", min_length=1, max_length=120)
    guide: str = Field(min_length=1, max_length=4000, pattern=r"\S")


type Template = ReportTemplate | ReportGuide


def private_path(data_root: Path) -> Path:
    return data_root / "config" / PRIVATE_NAME


def parse_template(text: str) -> Template:
    """The template in `text`, or a ValueError saying what is wrong with it."""
    try:
        loaded: object = yaml.safe_load(text)
        if isinstance(loaded, dict) and cast(dict[object, object], loaded).get("version") == 2:
            return ReportGuide.model_validate(loaded)
        template = ReportTemplate.model_validate(loaded)
    except (yaml.YAMLError, ValidationError) as error:
        raise ValueError(str(error).splitlines()[0][:160]) from error
    ids = [slot.id for slot in template.slots]
    unknown = [s.id for s in template.slots if s.by == "harness" and s.id not in HARNESS_SLOTS]
    if len(set(ids)) != len(ids) or unknown:
        raise ValueError("a section id is repeated, or the harness cannot write one of them")
    if not any(slot.by == "agent" for slot in template.slots):
        raise ValueError("a template needs at least one section the assistant writes")
    return template


@cache
def default_template() -> ReportGuide:
    """The packaged guide, read once: the model is frozen, so callers share it."""
    text = resources.files("chamberlain.runs").joinpath("report_default.yaml").read_text("utf-8")
    template = parse_template(text)
    assert isinstance(template, ReportGuide)
    return template


def _with_waiting(template: ReportTemplate) -> ReportTemplate:
    """The owner's layout, with the standard "Waiting for you" section first if it has none."""
    if any(slot.id == ALWAYS_FIRST for slot in template.slots):
        return template
    first = Slot(
        id=ALWAYS_FIRST, by="harness", heading="WAITING FOR YOU", style="orange", mark="🟧"
    )
    return template.model_copy(update={"slots": (first, *template.slots)})


def load_template(data_root: Path) -> tuple[Template, str | None]:
    """`(template, problem)`: the owner's layout when it is valid, else the standard one."""
    path = private_path(data_root)
    if not path.is_file():
        return default_template(), None
    try:
        if path.stat().st_size > TEMPLATE_MAX_BYTES:
            raise ValueError("the file is too large")
        template = parse_template(path.read_text(encoding="utf-8-sig"))
        return (_with_waiting(template) if isinstance(template, ReportTemplate) else template), None
    except (OSError, ValueError) as error:
        return default_template(), f"The private report layout could not be used ({error})."
