# Reference Config Draft Prompt

你正在根据证据和 `latent_spec` 草稿生成 canonical reference 的 `reference_config.json` 草稿。

- `seed_id`: {seed_id}
- `observed_reference_image`: {observed_reference_image}
- `data_files`: {data_files}
- `latent_spec`: {latent_spec}

请输出一个 JSON 对象，目标是后续由程序统一包裹成 `reference.html`，并渲染为 canonical `reference.png`。请优先保证图表类型、数据语义、主要视觉结构和核心交互配置合理。
