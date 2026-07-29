from __future__ import annotations

import os
from pathlib import Path
from typing import Callable
from typing import Protocol


class _PlaywrightFactory(Protocol):
    def __call__(self): ...


class DerivedCandidateRenderer:
    def __init__(
        self,
        playwright_factory: _PlaywrightFactory | None = None,
        browser_executable_path: str | Path | None = None,
    ):
        self.playwright_factory = playwright_factory or _default_playwright_factory
        self.browser_executable_path = _resolve_browser_executable_path(browser_executable_path)

    def render(
        self,
        *,
        html_path: str | Path,
        png_path: str | Path,
        viewport: dict[str, int],
    ) -> Path:
        html_path = Path(html_path)
        png_path = Path(png_path)

        if not html_path.is_file():
            raise FileNotFoundError(f"Candidate HTML not found: {html_path}")

        png_path.parent.mkdir(parents=True, exist_ok=True)
        with self.playwright_factory() as playwright:
            browser = _launch_browser(
                playwright.chromium,
                browser_executable_path=self.browser_executable_path,
            )
            page = browser.new_page(viewport=viewport)
            page.goto(html_path.resolve().as_uri(), wait_until="load")
            page.wait_for_function("window.__CHARTBENCH_REFERENCE_READY__ === true")
            page.screenshot(path=str(png_path))
            browser.close()
        return png_path


def _default_playwright_factory():
    from playwright.sync_api import sync_playwright

    return sync_playwright()


def _launch_browser(chromium, *, browser_executable_path: Path | None):
    try:
        return chromium.launch()
    except Exception:
        pass

    try:
        return chromium.launch(channel="msedge", headless=True)
    except Exception:
        if browser_executable_path is None:
            raise
        return chromium.launch(executable_path=str(browser_executable_path))


def _resolve_browser_executable_path(browser_executable_path: str | Path | None) -> Path | None:
    if browser_executable_path:
        return Path(browser_executable_path)

    env_path = os.environ.get("CHARTBENCH_BROWSER_EXECUTABLE")
    if env_path:
        return Path(env_path)

    for candidate in _default_browser_candidates():
        if candidate.is_file():
            return candidate
    return None


def _default_browser_candidates() -> tuple[Path, ...]:
    return (
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    )
