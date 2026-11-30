"""Asynchronous content thumbnail decoder and Tk image cache (GUI layer only).

Network fetches and disk caching stay in :mod:`mc_launcher.core.icons` (pure
standard library).  This UI-layer helper uses Pillow when available to decode,
pixel-bomb-check, resize, and round-corner icons on background worker threads,
while keeping *all* Tk ``PhotoImage`` / ``CTkImage`` creation strictly on the
main UI thread.
"""

from __future__ import annotations

import concurrent.futures
import threading
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

import customtkinter as ctk

from ..core.icons import fetch_icon
from .theme import ACCENT, BLUE, BORDER, CARD_ALT, MUTED, YELLOW, is_dark_mode, resolve_color

try:
    from PIL import Image, ImageDraw, ImageTk  # type: ignore[import-not-found]

    HAS_PIL = True
    Image.MAX_IMAGE_PIXELS = 4_000_000
except ImportError:  # pragma: no cover - graceful fallback when Pillow missing
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageTk = None  # type: ignore[assignment]
    HAS_PIL = False

TREE_ICON_SIZE = 24
DETAIL_ICON_SIZE = 56
MAX_IMAGE_DIMENSION = 2048
MAX_IMAGE_PIXELS = 4_000_000

_TYPE_BADGE_COLORS = {
    "mod": ACCENT,
    "modpack": BLUE,
    "resourcepack": YELLOW,
    "shader": ("#8250df", "#b392f0"),
    "datapack": ("#bf5700", "#f0883e"),
}

_TYPE_LETTERS = {
    "mod": "M",
    "modpack": "P",
    "resourcepack": "R",
    "shader": "S",
    "datapack": "D",
}


def _round_corners(image: "Image.Image", radius: int) -> "Image.Image":
    mask = Image.new("L", image.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, image.size[0] - 1, image.size[1] - 1), radius=radius, fill=255)
    result = image.copy()
    alpha = result.getchannel("A")
    # Intersect existing transparency with rounded mask
    from PIL import ImageChops  # type: ignore[import-not-found]

    result.putalpha(ImageChops.darker(alpha, mask))
    return result


def _fit_square_rgba(image: "Image.Image", size: int, radius: int) -> "Image.Image":
    rgba = image.convert("RGBA")
    rgba.thumbnail((size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    offset_x = (size - rgba.width) // 2
    offset_y = (size - rgba.height) // 2
    canvas.paste(rgba, (offset_x, offset_y), rgba)
    if radius > 0:
        return _round_corners(canvas, radius)
    return canvas


def decode_icon_variants(
    path: Path,
    *,
    tree_size: int = TREE_ICON_SIZE,
    detail_size: int = DETAIL_ICON_SIZE,
) -> tuple[Any, Any] | None:
    """Decode an icon file into (24x24, 56x56) RGBA Pillow images, or None."""
    if not HAS_PIL:
        return None
    try:
        with Image.open(path) as img:
            width, height = img.size
            if (
                width <= 0
                or height <= 0
                or width > MAX_IMAGE_DIMENSION
                or height > MAX_IMAGE_DIMENSION
                or (width * height) > MAX_IMAGE_PIXELS
            ):
                return None
            img.load()
            small = _fit_square_rgba(img, tree_size, radius=5)
            large = _fit_square_rgba(img, detail_size, radius=10)
            return small, large
    except Exception:  # noqa: BLE001 - corrupt/unsupported image falls back to placeholder
        return None


def _build_placeholder_pil(content_type: str, size: int) -> "Image.Image":
    bg_hex = resolve_color(CARD_ALT)
    border_hex = resolve_color(BORDER)
    accent_hex = resolve_color(_TYPE_BADGE_COLORS.get(content_type, MUTED))
    radius = 5 if size <= 28 else 10

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        (0, 0, size - 1, size - 1),
        radius=radius,
        fill=bg_hex,
        outline=border_hex,
        width=1,
    )
    pad = max(4, size // 5)
    inner_r = max(3, radius // 2)
    draw.rounded_rectangle(
        (pad, pad, size - 1 - pad, size - 1 - pad),
        radius=inner_r,
        fill=accent_hex,
    )
    return canvas


class _MasteredCTkImage(ctk.CTkImage):
    """CTkImage bound to an explicit Tk master to avoid stale _default_root."""

    def __init__(
        self,
        *,
        master: tk.Misc | None = None,
        light_image: "Image.Image | None" = None,
        dark_image: "Image.Image | None" = None,
        size: tuple[int, int] = (DETAIL_ICON_SIZE, DETAIL_ICON_SIZE),
    ) -> None:
        self._master = master
        super().__init__(light_image=light_image, dark_image=dark_image, size=size)

    def _get_scaled_light_photo_image(self, scaled_size: tuple[int, int]) -> "ImageTk.PhotoImage":
        if scaled_size in self._scaled_light_photo_images:
            return self._scaled_light_photo_images[scaled_size]
        photo = ImageTk.PhotoImage(
            self._light_image.resize(scaled_size), master=self._master
        )
        self._scaled_light_photo_images[scaled_size] = photo
        return photo

    def _get_scaled_dark_photo_image(self, scaled_size: tuple[int, int]) -> "ImageTk.PhotoImage":
        if scaled_size in self._scaled_dark_photo_images:
            return self._scaled_dark_photo_images[scaled_size]
        photo = ImageTk.PhotoImage(
            self._dark_image.resize(scaled_size), master=self._master
        )
        self._scaled_dark_photo_images[scaled_size] = photo
        return photo


class AsyncIconLoader:
    """Thread-pooled icon fetcher + main-thread Tk image LRU cache."""

    def __init__(
        self,
        master: tk.Misc | None = None,
        *,
        max_workers: int = 4,
        mem_limit: int = 160,
        fetcher: Callable[[str], Path | None] = fetch_icon,
    ) -> None:
        self._master = master
        self._mem_limit = max(20, int(mem_limit))
        self._fetcher = fetcher
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, min(6, int(max_workers))),
            thread_name_prefix="icon-fetch",
        )
        self._lock = threading.Lock()
        self._closed = False
        self._cancel = threading.Event()
        self._inflight: dict[str, list[Callable[[str, Any, Any], None]]] = {}
        self._pil_cache: OrderedDict[str, tuple[Any, Any]] = OrderedDict()
        self._tree_images: OrderedDict[str, Any] = OrderedDict()
        self._detail_images: OrderedDict[str, Any] = OrderedDict()
        self._placeholders_tree: dict[tuple[str, bool], Any] = {}
        self._placeholders_detail: dict[tuple[str, bool], Any] = {}

    def set_master(self, master: tk.Misc) -> None:
        self._master = master

    def clear_theme_placeholders(self) -> None:
        self._placeholders_tree.clear()
        self._placeholders_detail.clear()

    def placeholder_tree_image(self, content_type: str) -> Any:
        key = (str(content_type or "mod"), is_dark_mode())
        cached = self._placeholders_tree.get(key)
        if cached is not None:
            return cached
        if HAS_PIL:
            pil = _build_placeholder_pil(key[0], TREE_ICON_SIZE)
            img: Any = ImageTk.PhotoImage(pil, master=self._master)
        else:
            img = tk.PhotoImage(
                width=TREE_ICON_SIZE, height=TREE_ICON_SIZE, master=self._master
            )
            fill = resolve_color(_TYPE_BADGE_COLORS.get(key[0], MUTED))
            img.put(fill, to=(4, 4, TREE_ICON_SIZE - 4, TREE_ICON_SIZE - 4))
        self._placeholders_tree[key] = img
        return img

    def placeholder_detail_image(self, content_type: str) -> Any | None:
        if not HAS_PIL:
            return None
        key = (str(content_type or "mod"), is_dark_mode())
        cached = self._placeholders_detail.get(key)
        if cached is not None:
            return cached
        pil = _build_placeholder_pil(key[0], DETAIL_ICON_SIZE)
        img = _MasteredCTkImage(
            master=self._master,
            light_image=pil,
            dark_image=pil,
            size=(DETAIL_ICON_SIZE, DETAIL_ICON_SIZE),
        )
        self._placeholders_detail[key] = img
        return img

    def get_tree_image(self, url: str) -> Any | None:
        clean = str(url or "").strip()
        if not clean or not HAS_PIL:
            return None
        existing = self._tree_images.get(clean)
        if existing is not None:
            self._tree_images.move_to_end(clean)
            return existing
        with self._lock:
            pair = self._pil_cache.get(clean)
        if pair is None:
            return None
        return self.make_tree_image(clean, pair[0])

    def get_detail_image(self, url: str) -> Any | None:
        clean = str(url or "").strip()
        if not clean or not HAS_PIL:
            return None
        existing = self._detail_images.get(clean)
        if existing is not None:
            self._detail_images.move_to_end(clean)
            return existing
        with self._lock:
            pair = self._pil_cache.get(clean)
        if pair is None:
            return None
        return self.make_detail_image(clean, pair[1])

    def make_tree_image(self, url: str, pil_small: Any) -> Any | None:
        if not HAS_PIL or pil_small is None:
            return None
        clean = str(url or "").strip()
        existing = self._tree_images.get(clean)
        if existing is not None:
            self._tree_images.move_to_end(clean)
            return existing
        photo = ImageTk.PhotoImage(pil_small, master=self._master)
        self._tree_images[clean] = photo
        while len(self._tree_images) > self._mem_limit:
            self._tree_images.popitem(last=False)
        return photo

    def make_detail_image(self, url: str, pil_large: Any) -> Any | None:
        if not HAS_PIL or pil_large is None:
            return None
        clean = str(url or "").strip()
        existing = self._detail_images.get(clean)
        if existing is not None:
            self._detail_images.move_to_end(clean)
            return existing
        img = _MasteredCTkImage(
            master=self._master,
            light_image=pil_large,
            dark_image=pil_large,
            size=(DETAIL_ICON_SIZE, DETAIL_ICON_SIZE),
        )
        self._detail_images[clean] = img
        while len(self._detail_images) > max(40, self._mem_limit // 2):
            self._detail_images.popitem(last=False)
        return img

    def request(
        self,
        url: str,
        callback: Callable[[str, Any, Any], None],
    ) -> None:
        clean = str(url or "").strip()
        if not clean or not HAS_PIL:
            return
        with self._lock:
            if self._closed:
                return
            cached = self._pil_cache.get(clean)
            if cached is not None:
                self._pil_cache.move_to_end(clean)
                small, large = cached
            else:
                small = large = None
                waiters = self._inflight.get(clean)
                if waiters is not None:
                    waiters.append(callback)
                    return
                self._inflight[clean] = [callback]
        if small is not None:
            callback(clean, small, large)
            return
        try:
            self._executor.submit(self._worker, clean)
        except RuntimeError:
            with self._lock:
                self._inflight.pop(clean, None)

    def _worker(self, url: str) -> None:
        small = large = None
        if not self._closed and not self._cancel.is_set():
            try:
                try:
                    path = self._fetcher(url, cancel=self._cancel)  # type: ignore[call-arg]
                except TypeError:
                    path = self._fetcher(url)
                if path is not None:
                    decoded = decode_icon_variants(path)
                    if decoded is not None:
                        small, large = decoded
            except Exception:  # noqa: BLE001 - icon fetch is strictly best-effort
                small = large = None

        with self._lock:
            callbacks = self._inflight.pop(url, [])
            if small is not None and large is not None and not self._closed:
                self._pil_cache[url] = (small, large)
                self._pil_cache.move_to_end(url)
                while len(self._pil_cache) > self._mem_limit:
                    self._pil_cache.popitem(last=False)
            closed = self._closed
        if closed or small is None or large is None:
            return
        for cb in callbacks:
            try:
                cb(url, small, large)
            except Exception:  # noqa: BLE001
                pass

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            self._cancel.set()
            self._inflight.clear()
            self._pil_cache.clear()
        self._tree_images.clear()
        self._detail_images.clear()
        self._placeholders_tree.clear()
        self._placeholders_detail.clear()
        self._executor.shutdown(wait=False, cancel_futures=True)
