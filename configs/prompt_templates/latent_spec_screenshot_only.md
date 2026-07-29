# Latent Spec Draft Prompt For Screenshot-Only Seed

你正在根据截图主导的证据生成 `latent_spec` 草稿。

- `seed_id`: {seed_id}
- `source_type`: {source_type}
- `source_ref`: {source_ref}
- `observed_reference_image`: {observed_reference_image}
- `data_files`: {data_files}
- `visible_text`: {visible_text}
- `interaction_observations`: {interaction_observations}

请输出一个 JSON 对象，尽量贴合仓库里的 `latent_spec.schema.json`。由于这是 `screenshot_only`，请在不确定时优先保守填写，并避免虚构不可见的信息。
