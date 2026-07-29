# Latent Spec Draft Prompt

你正在根据真实交互图表证据生成 `latent_spec` 草稿。

- `seed_id`: {seed_id}
- `source_type`: {source_type}
- `source_ref`: {source_ref}
- `observed_reference_image`: {observed_reference_image}
- `data_files`: {data_files}
- `visible_text`: {visible_text}
- `interaction_observations`: {interaction_observations}

请输出一个 JSON 对象，尽量贴合仓库里的 `latent_spec.schema.json`。如果某些字段不确定，也请给出你最合理的草稿，并把 `confidence` 设得更保守。
