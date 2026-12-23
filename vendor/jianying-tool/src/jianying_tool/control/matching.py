"""Locate elements in a screenshot by normalized cross-correlation.

Matching is done by appearance rather than stored coordinates, because the
layout is not uniform under resize: measured on this machine, the sidebar stays
put, a right-anchored button tracks the window edge exactly, but the circular
tool row moves non-monotonically (x went 948 -> 944 -> 984 as the window
widened). No linear model covers that, matching does.

It also has to cope with the app re-laying-out at smaller sizes, so templates
are tried at a spread of scales.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Match:
    """Where a template was found, in image (window-relative) pixels."""

    center_x: float
    center_y: float
    score: float
    width: int
    height: int

    @property
    def center(self) -> tuple[float, float]:
        return self.center_x, self.center_y

    def __str__(self) -> str:  # pragma: no cover - debugging aid
        return f"Match(center=({self.center_x:.0f},{self.center_y:.0f}), score={self.score:.3f})"


# Two ranges in one list, because there are two different reasons a control is
# not the size its template was captured at.
#
# Shrinking, from the app's own re-layout: Jianying renders its toolbar smaller
# as the window narrows, so a template captured at one size scores around 0.77
# at another. Measured sweep of the editor:
#
#     1936x1048  button 1.000      1750x950  0.809
#     1850x1000  button 0.923      1469x768  0.774
#
# The lower bound is what the app actually allows — the editor will not go
# below 1469 wide against a 1936 maximum — and searching below it only
# manufactures matches, because a blurrier downscaled template correlates with
# generic dark regions and inflates the off-page anchor scores that the page
# margin depends on.
#
# Growing, from the display scale. The library records the scale it was
# captured at (display_scale 1.0), and Windows at 125% renders every control a
# quarter larger in physical pixels. Measured on this machine switched to 125%:
#
#     without 1.25          导出 button 0.732 — under the 0.85 gate, refused
#     with it                         0.965
#
# and the off-page anchors moved by at most 0.006, so the margin is intact.
# 1.5 is there for 150% on the same reasoning; a factor with no scale near it
# still needs the library re-recorded, which is what scripts/ and the notes in
# the design doc are about.
DEFAULT_SCALES = (1.0, 1.5, 0.92, 1.25, 0.84, 0.76)


def to_grey(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("L"), dtype=np.float64)


def _rescale(template: Image.Image, scale: float) -> Image.Image:
    width = max(4, int(round(template.width * scale)))
    height = max(4, int(round(template.height * scale)))
    return template.resize((width, height), Image.LANCZOS)


def _integral(array: np.ndarray) -> np.ndarray:
    """Summed-area table with a zero border, so window sums cost O(1)."""
    out = np.zeros((array.shape[0] + 1, array.shape[1] + 1), dtype=np.float64)
    out[1:, 1:] = array.cumsum(axis=0).cumsum(axis=1)
    return out


def _window_sums(integral: np.ndarray, height: int, width: int) -> np.ndarray:
    return (integral[height:, width:] - integral[:-height, width:]
            - integral[height:, :-width] + integral[:-height, :-width])


class Matcher:
    """One image, many templates and scales.

    The image's FFT dominates the cost of a normalized cross-correlation, and
    a scale sweep multiplies that by the number of scales — measured at 16 to
    37 seconds for a single page identification across seven scales. Computing
    the image side once and reusing it makes the sweep affordable, with the
    per-window sums read from a summed-area table rather than produced by
    another correlation.
    """

    def __init__(self, image: Image.Image):
        self.grey = to_grey(image)
        self._fft = np.fft.rfft2(self.grey)
        self._integral = _integral(self.grey)
        self._integral_sq = _integral(self.grey ** 2)

    def ncc(self, template: Image.Image) -> np.ndarray:
        """Normalized cross-correlation (Lewis 1995), valid mode."""
        t = to_grey(template)
        kh, kw = t.shape
        if self.grey.shape[0] < kh or self.grey.shape[1] < kw:
            raise ValueError(
                f"template {t.shape} is larger than image {self.grey.shape}"
            )
        n = kh * kw
        zero_mean = t - t.mean()
        norm = np.sqrt((zero_mean ** 2).sum())
        if norm < 1e-9:
            raise ValueError("template is flat; it carries no signal to match on")

        kernel = np.fft.rfft2(zero_mean, s=self.grey.shape)
        numerator = np.fft.irfft2(self._fft * np.conj(kernel), s=self.grey.shape)
        numerator = numerator[: self.grey.shape[0] - kh + 1,
                              : self.grey.shape[1] - kw + 1]

        local = _window_sums(self._integral, kh, kw)
        local_sq = _window_sums(self._integral_sq, kh, kw)
        denominator = np.sqrt(np.maximum(local_sq - local ** 2 / n, 1e-9))
        return numerator / (denominator * norm)

    def find(self, template: Image.Image) -> Match:
        scores = self.ncc(template)
        iy, ix = np.unravel_index(int(np.argmax(scores)), scores.shape)
        th, tw = template.size[1], template.size[0]
        return Match(
            center_x=float(ix) + tw / 2.0,
            center_y=float(iy) + th / 2.0,
            score=float(scores[iy, ix]),
            width=tw,
            height=th,
        )

    def find_scaled(self, template: Image.Image,
                    *, scales: tuple[float, ...] = DEFAULT_SCALES) -> Match:
        best: Match | None = None
        for scale in scales:
            candidate = template if scale == 1.0 else _rescale(template, scale)
            try:
                result = self.find(candidate)
            except ValueError:
                continue
            if best is None or result.score > best.score:
                best = result
        if best is None:
            raise ValueError("no scale produced a usable match")
        return best


# How far a control may have moved from where it was last recorded, as a
# fraction of the window. It is a fraction rather than a pixel count because
# the error is one: the sidebar stays put (0% of the width), a right-anchored
# button tracks the edge exactly, but the circular tool row moved 948 -> 944 ->
# 984 as the window widened. Measured across 1936x1048, 1750x950 and 1469x768,
# these bounds cover every element in the library without a single fallback.
HINT_PAD_X, HINT_PAD_Y = 0.12, 0.10

# A hinted match below this is treated as "the hint missed" and the whole image
# is searched instead. That is what keeps this an optimisation rather than a
# behaviour change: whenever the fast path cannot produce the answer the slow
# path would have, the slow path runs.
HINT_MIN_SCORE = 0.80


@dataclass(frozen=True)
class Hint:
    """Where an element was last seen, as a fraction of its window."""

    x: float
    y: float

    def region(self, size: tuple[int, int],
               *, pad_x: float = HINT_PAD_X,
               pad_y: float = HINT_PAD_Y) -> tuple[int, int, int, int]:
        """The box to search, clipped to the image."""
        width, height = size
        centre_x, centre_y = self.x * width, self.y * height
        half_w, half_h = pad_x * width, pad_y * height
        return (max(0, int(centre_x - half_w)), max(0, int(centre_y - half_h)),
                min(width, int(centre_x + half_w)), min(height, int(centre_y + half_h)))


def _shift(match: Match, left: int, top: int) -> Match:
    """A match found in a crop, moved back into the coordinates of the whole."""
    return Match(center_x=match.center_x + left, center_y=match.center_y + top,
                 score=match.score, width=match.width, height=match.height)


class Searcher:
    """One image, many templates, each tried near its recorded place first.

    Building this costs nothing; the image-wide transform a correlation needs
    is created on first use, so an element that is found where it was last seen
    never pays for it. The counters are what the cross-size measurements read.
    """

    def __init__(self, image: Image.Image, *, scales: tuple[float, ...] = DEFAULT_SCALES):
        self.image = image
        self.scales = scales
        self._full: Matcher | None = None
        self.near_hits = 0
        self.full_searches = 0

    def find_near(self, template: Image.Image, hint: Hint,
                  *, gate: float = HINT_MIN_SCORE) -> Match | None:
        """The best match inside the hinted window, or None if it is not there."""
        box = hint.region(self.image.size)
        if box[2] - box[0] < template.width or box[3] - box[1] < template.height:
            return None
        try:
            found = Matcher(self.image.crop(box)).find_scaled(template, scales=self.scales)
        except ValueError:
            return None
        if found.score < gate:
            return None
        self.near_hits += 1
        return _shift(found, box[0], box[1])

    def find_everywhere(self, template: Image.Image) -> Match:
        if self._full is None:
            self._full = Matcher(self.image)
        self.full_searches += 1
        return self._full.find_scaled(template, scales=self.scales)

    @property
    def used_hint(self) -> float:
        """Share of lookups answered without a whole-image search."""
        total = self.near_hits + self.full_searches
        return self.near_hits / total if total else 0.0


def best_of(searcher: Searcher, variants: list[tuple[str, Image.Image]],
            *, hint: Hint | None = None, gate: float = HINT_MIN_SCORE,
            fallback: bool = True) -> tuple[Match | None, str, list[str]]:
    """(match, state, tried) — the best of an element's appearances.

    The hinted window is tried for *every* appearance before the whole image is
    searched for any of them, rather than falling back appearance by
    appearance. The editor's 导出 button stores its inactive look first, and
    that look scores about 0.80 against the button while the window is active —
    so a per-appearance fallback would pay for a whole-image search on it and
    then find the active appearance near the hint anyway.

    `fallback=False` stops after the hinted window. That is only for the caller
    that is deliberately asking a cheap question — "is this element where it
    was recorded" — and will ask again, thoroughly, if the answer is no. With
    the fallback left on, such a caller pays for the whole-image search anyway
    and the cheap question costs exactly what the expensive one does.
    """
    tried: list[str] = []

    def attempt(state: str, template: Image.Image, near: bool) -> Match | None:
        try:
            found = (searcher.find_near(template, hint, gate=gate) if near
                     else searcher.find_everywhere(template))
        except ValueError as exc:
            tried.append(f"{state}: unusable ({exc})")
            return None
        if found is None:
            tried.append(f"{state}: under {gate:.2f} near the recorded position")
            return None
        tried.append(f"{state}={found.score:.3f}")
        return found

    if hint is not None:
        hits = [(m, state) for state, template in variants
                if (m := attempt(state, template, True)) is not None]
        if hits:
            return (*max(hits, key=lambda pair: pair[0].score), tried)
        if not fallback:
            return None, "", tried

    found = [(m, state) for state, template in variants
             if (m := attempt(state, template, False)) is not None]
    if not found:
        return None, "", tried
    return (*max(found, key=lambda pair: pair[0].score), tried)


def find(image: Image.Image, template: Image.Image) -> Match:
    """Best match of `template` inside `image`, at its original scale."""
    return Matcher(image).find(template)


def find_scaled(image: Image.Image, template: Image.Image,
                *, scales: tuple[float, ...] = DEFAULT_SCALES) -> Match:
    """Best match across a spread of template scales.

    Prefer holding onto a Matcher and calling its method when several
    templates or scales are involved; building one per call throws away the
    cached image side that makes the sweep cheap.
    """
    return Matcher(image).find_scaled(template, scales=scales)
