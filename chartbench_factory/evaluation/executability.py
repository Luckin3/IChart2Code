from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from typing import Protocol

from chartbench_factory.seeds.derived_candidate_renderer import (
    _launch_browser,
    _resolve_browser_executable_path,
)


class _PlaywrightFactory(Protocol):
    def __call__(self): ...


class ExecutabilityEvaluator:
    def __init__(
        self,
        playwright_factory: _PlaywrightFactory | None = None,
        browser_executable_path: str | Path | None = None,
    ) -> None:
        self.playwright_factory = playwright_factory or _default_playwright_factory
        self.browser_executable_path = _resolve_browser_executable_path(browser_executable_path)

    def evaluate(
        self,
        *,
        html_path: str | Path,
        viewport: dict[str, int],
        screenshot_path: str | Path | None = None,
    ) -> dict[str, Any]:
        html_path = Path(html_path)
        screenshot_path = Path(screenshot_path) if screenshot_path else None
        html_text = html_path.read_text(encoding="utf-8", errors="ignore") if html_path.is_file() else ""
        remote_refs = _find_remote_resource_references(html_text)
        console_errors: list[str] = []
        page_errors: list[str] = []
        remote_requests: list[str] = []
        runtime_snapshot: dict[str, Any] = {}
        screenshot_size = 0
        load_error: str | None = None

        if not html_path.is_file():
            load_error = f"HTML file not found: {html_path}"
        else:
            try:
                with self.playwright_factory() as playwright:
                    browser = _launch_browser(
                        playwright.chromium,
                        browser_executable_path=self.browser_executable_path,
                    )
                    page = browser.new_page(viewport=viewport)
                    page.on("console", lambda msg: _collect_console_error(msg, console_errors))
                    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                    page.route("**/*", _remote_blocking_route(remote_requests))
                    page.goto(html_path.resolve().as_uri(), wait_until="load", timeout=15000)
                    _safe_wait_for_load_state(page)
                    _safe_wait(page, 350)
                    runtime_snapshot = page.evaluate(_RUNTIME_SNAPSHOT_SCRIPT)
                    if screenshot_path:
                        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(screenshot_path), full_page=False)
                        screenshot_size = screenshot_path.stat().st_size if screenshot_path.is_file() else 0
                    else:
                        screenshot = page.screenshot(full_page=False)
                        screenshot_size = len(screenshot) if isinstance(screenshot, bytes) else Path(screenshot).stat().st_size
                    browser.close()
            except Exception as exc:  # pragma: no cover - exercised via integration/browser runs.
                load_error = str(exc)

        checks = {
            "html_file_exists": {"passed": html_path.is_file(), "evidence": str(html_path)},
            "html_loads": {"passed": load_error is None, "evidence": load_error or "Loaded without fatal exception."},
            "no_critical_console_errors": {"passed": not console_errors and not page_errors, "evidence": console_errors + page_errors},
            "offline_runtime": {
                "passed": not remote_refs and not remote_requests,
                "evidence": {"remote_resource_references": remote_refs, "remote_requests": remote_requests},
            },
            "chart_container_visible": {
                "passed": _chart_visible(runtime_snapshot),
                "evidence": runtime_snapshot.get("container", {}),
            },
            "screenshot_nonempty": {"passed": screenshot_size > 1024, "evidence": {"screenshot_size": screenshot_size}},
        }
        failed_checks = [name for name, check in checks.items() if not check["passed"]]
        if remote_refs and "remote_resource_reference" not in failed_checks:
            failed_checks.append("remote_resource_reference")

        return {
            "passed": not failed_checks,
            "checks": checks,
            "failed_checks": failed_checks,
            "runtime": runtime_snapshot,
            "console_errors": console_errors,
            "page_errors": page_errors,
            "remote_resource_references": remote_refs,
            "remote_requests": remote_requests,
            "screenshot_path": str(screenshot_path) if screenshot_path else None,
        }


def _default_playwright_factory():
    from playwright.sync_api import sync_playwright

    return sync_playwright()


def _find_remote_resource_references(html_text: str) -> list[str]:
    searchable_html = _strip_inline_script_bodies(html_text)
    patterns = [
        r"""(?:src|href)\s*=\s*["'](https?://[^"']+)["']""",
        r"""url\(\s*["']?(https?://[^"')]+)["']?\s*\)""",
    ]
    matches: list[str] = []
    for pattern in patterns:
        matches.extend(match.group(1) for match in re.finditer(pattern, searchable_html, flags=re.IGNORECASE))
    return matches


def _strip_inline_script_bodies(html_text: str) -> str:
    def replace_script(match: re.Match[str]) -> str:
        opening_tag = match.group(1)
        return f"{opening_tag}</script>"

    return re.sub(
        r"(<script\b[^>]*>).*?</script>",
        replace_script,
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )


def _remote_blocking_route(remote_requests: list[str]):
    def handler(route) -> None:
        url = route.request.url
        if url.startswith(("http://", "https://", "ws://", "wss://", "ftp://")):
            remote_requests.append(url)
            route.abort()
            return
        route.continue_()

    return handler


def _collect_console_error(msg, console_errors: list[str]) -> None:
    if getattr(msg, "type", None) == "error":
        console_errors.append(str(getattr(msg, "text", "")))


def _safe_wait_for_load_state(page) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=2500)
    except Exception:
        return


def _safe_wait(page, timeout: int) -> None:
    try:
        page.wait_for_timeout(timeout)
    except Exception:
        return


def _chart_visible(snapshot: dict[str, Any]) -> bool:
    container = snapshot.get("container") or {}
    return bool(
        container.get("visible")
        and container.get("width", 0) > 10
        and container.get("height", 0) > 10
        and (
            snapshot.get("chart_count", 0) > 0
            or snapshot.get("canvas_count", 0) > 0
            or snapshot.get("svg_count", 0) > 0
        )
    )


_RUNTIME_SNAPSHOT_SCRIPT = r"""
() => {
  const elements = Array.from(document.querySelectorAll('*'));
  const options = [];
  if (window.echarts && window.echarts.getInstanceByDom) {
    for (const el of elements) {
      try {
        const instance = window.echarts.getInstanceByDom(el);
        if (instance) {
          options.push(instance.getOption());
        }
      } catch (error) {}
    }
  }
  const chartEl = document.querySelector('#chart') || document.querySelector('canvas') || document.querySelector('svg') || document.body;
  const rect = chartEl ? chartEl.getBoundingClientRect() : { width: 0, height: 0 };
  const style = chartEl ? window.getComputedStyle(chartEl) : null;
  return {
    chart_count: options.length,
    options,
    visible_text: document.body ? document.body.innerText : '',
    canvas_count: document.querySelectorAll('canvas').length,
    svg_count: document.querySelectorAll('svg').length,
    container: {
      visible: !!chartEl && rect.width > 0 && rect.height > 0 && (!style || style.visibility !== 'hidden' && style.display !== 'none'),
      width: rect.width,
      height: rect.height
    }
  };
}
"""
