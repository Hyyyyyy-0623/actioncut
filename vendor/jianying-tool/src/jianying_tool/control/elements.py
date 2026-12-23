"""Load the element template library.

Templates are stored per page and per control state. State matters: a toggle
template captured while it was on will happily match while the control is off
if the two looks are close, so the recorded state is part of the identity of a
template rather than decoration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image

from . import matching

ELEMENTS_DIR = Path(__file__).parent / "elements"
INDEX_PATH = ELEMENTS_DIR / "index.json"


@dataclass(frozen=True)
class ElementSpec:
    name: str
    page: str
    file: Path
    state: str
    description: str
    box: tuple[int, int, int, int] | None     # None when cropped from another image
    # Alternative appearances of the same control. One template cannot cover
    # a control that renders differently by state: the editor's 导出 button
    # fills (0,193,205) while its window is active and (0,77,82) while it is
    # not, and each template scores about 0.80 against the other appearance —
    # below the acceptance gate, so whichever one is missing looks absent.
    variants: tuple[tuple[Path, str], ...] = ()
    # Where the control sat when it was recorded, as a fraction of the window.
    # A hint, not a coordinate: the search still matches pixels, it just starts
    # near here instead of sweeping the whole window, which is 14-24x cheaper.
    # Record it with scripts/record_positions.py.
    at: tuple[float, float] | None = None

    @property
    def hint(self) -> matching.Hint | None:
        return matching.Hint(*self.at) if self.at else None

    def load(self) -> Image.Image:
        return Image.open(self.file).convert("RGB")

    def load_all(self) -> list[tuple[str, Image.Image]]:
        """Every stored appearance, primary first, as (state, image)."""
        out = [(self.state, self.load())]
        for path, state in self.variants:
            if path.exists():
                out.append((state, Image.open(path).convert("RGB")))
        return out


@dataclass(frozen=True)
class PageSpec:
    name: str
    title_pattern: str
    captured_size: tuple[int, int]
    elements: dict[str, ElementSpec]


@lru_cache(maxsize=1)
def _index() -> dict:
    if not INDEX_PATH.exists():
        raise FileNotFoundError(f"element index missing: {INDEX_PATH}")
    return json.loads(INDEX_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def page(name: str) -> PageSpec:
    raw = _index()["pages"][name]
    elements = {}
    for element_name, spec in raw["elements"].items():
        box = tuple(spec["box"]) if spec.get("box") else None
        variants = tuple(
            (ELEMENTS_DIR / v["file"], v.get("state", "variant"))
            for v in spec.get("variants", [])
        )
        elements[element_name] = ElementSpec(
            name=element_name,
            page=name,
            file=ELEMENTS_DIR / spec["file"],
            state=spec.get("state", "unknown"),
            description=spec.get("description", ""),
            box=box,
            variants=variants,
            at=tuple(spec["at"]) if spec.get("at") else None,
        )
    return PageSpec(
        name=name,
        title_pattern=raw["window_title_pattern"],
        captured_size=tuple(raw["window_size_when_captured"]),
        elements=elements,
    )


def element(page_name: str, element_name: str) -> ElementSpec:
    spec = page(page_name)
    try:
        return spec.elements[element_name]
    except KeyError:
        known = ", ".join(sorted(spec.elements))
        raise KeyError(
            f"no element {element_name!r} on page {page_name!r}; known: {known}"
        ) from None


def notes() -> list[str]:
    return list(_index().get("notes", []))


def metadata() -> dict:
    data = _index()
    return {k: v for k, v in data.items() if k != "pages"}
