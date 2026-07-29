from __future__ import annotations

from chartbench_factory.evaluation.executability import _find_remote_resource_references


def test_remote_resource_scan_ignores_inline_vendor_attribution_urls() -> None:
    html = """
    <html>
      <head>
        <script data-chartbench-lib="echarts-gl">
          const option = {attribution: '&copy; <a href="http://osm.org">OpenStreetMap</a>'};
        </script>
      </head>
      <body>
        <div style="background-image: url('https://cdn.example.com/tile.png')"></div>
      </body>
    </html>
    """

    assert _find_remote_resource_references(html) == ["https://cdn.example.com/tile.png"]
