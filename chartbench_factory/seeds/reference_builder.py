from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class ReferenceBuildResult:
    config_path: str
    html_path: str


class ReferenceBuilder:
    DEFAULT_VIEWPORT = {"width": 1200, "height": 900}

    def __init__(self, repo_root: str | Path):
        self.repo_root = Path(repo_root)
        self.template_path = (
            self.repo_root / "configs" / "reference" / "reference_page_template.html"
        )

    def build(self, seed_id: str, reference_config: dict[str, Any]) -> ReferenceBuildResult:
        canonical_dir = self.repo_root / "artifacts" / "benchmark" / "canonical" / seed_id
        canonical_dir.mkdir(parents=True, exist_ok=True)

        config_document = {
            "seed_id": seed_id,
            "viewport": self.DEFAULT_VIEWPORT,
            **reference_config,
        }
        config_path = canonical_dir / "reference_config.json"
        config_path.write_text(
            json.dumps(config_document, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        embedded_config_json = json.dumps(config_document, ensure_ascii=False, indent=2).replace(
            "</script", "<\\/script"
        )
        html = self.template_path.read_text(encoding="utf-8").format(
            title=reference_config.get("title", seed_id),
            viewport_width=self.DEFAULT_VIEWPORT["width"],
            viewport_height=self.DEFAULT_VIEWPORT["height"],
            config_file="reference_config.json",
            embedded_config_json=embedded_config_json,
        )
        if "reference-config-data" not in html:
            inline_tag = (
                '<script id="reference-config-data" type="application/json">'
                f"{embedded_config_json}</script>"
            )
            html = html.replace("</body>", f"{inline_tag}</body>") if "</body>" in html else f"{html}{inline_tag}"
        html_path = canonical_dir / "reference.html"
        html_path.write_text(html, encoding="utf-8")
        return ReferenceBuildResult(config_path=str(config_path), html_path=str(html_path))
