const ENUMS = {
  sourceType: ["native", "recoverable", "screenshot_only"],
  reviewStatus: ["draft", "reconstructed", "auto_verified", "human_verified", "approved"],
  confidence: ["high", "medium", "low"],
  dataFamily: ["categorical", "time_series", "multi_series", "distribution", "matrix", "hierarchical", "relational", "multivariate", "geospatial", "composed"],
  scaleTag: ["small", "medium", "large"],
  difficulty: ["easy", "medium", "hard"],
  chartForm: ["bar", "stacked_bar", "line", "area", "stacked_area", "pie", "dot", "heatmap", "radar", "boxplot", "sunburst", "treemap", "parallel", "sankey", "chord", "graph", "funnel", "map", "mixed"],
  layout: ["single_view", "multi_view"],
  interactionType: ["tooltip", "legend_toggle", "zoom", "brush", "filter", "highlight", "drilldown", "select"],
  trigger: ["hover", "click", "drag", "wheel", "dblclick", "programmatic"],
  importance: ["required", "optional"],
  match: ["acceptable", "borderline", "unacceptable"],
  allowedEdits: ["data_replace", "style_change", "interaction_add", "interaction_remove", "chart_form_change"],
};

const SOURCE_TIPS = {
  native: "native 表示你已经掌握原始数据以及较稳定的图表实现信息，后续整理成本最低。",
  recoverable: "recoverable 表示原始代码不完整，但你仍然有较强证据可以支持重建。",
  screenshot_only: "screenshot_only 风险最高，通常只有截图证据，建议把 confidence 设得更保守。",
};

const state = { payload: null };

document.addEventListener("DOMContentLoaded", async () => {
  [["source-type", ENUMS.sourceType], ["review-status", ENUMS.reviewStatus], ["confidence", ENUMS.confidence], ["data-family", ENUMS.dataFamily], ["scale-tag", ENUMS.scaleTag], ["difficulty", ENUMS.difficulty], ["chart-form", ENUMS.chartForm], ["layout", ENUMS.layout], ["semantic-match", ENUMS.match], ["interaction-match", ENUMS.match]].forEach(([id, values]) => populateSelect(id, values));
  renderAllowedEdits([]);
  bindButtons();
  await loadSeed("seed_0001");
});

function bindButtons() {
  document.getElementById("load-button").addEventListener("click", async () => {
    await loadSeed(document.getElementById("seed-id").value.trim() || "seed_0001");
  });
  document.getElementById("validate-button").addEventListener("click", async () => {
    syncPayloadFromForm();
    renderStatus(await postJson("/api/validate", state.payload));
  });
  document.getElementById("save-button").addEventListener("click", async () => {
    syncPayloadFromForm();
    const response = await fetch("/api/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(state.payload) });
    const result = await response.json();
    renderStatus(result);
    if (response.ok) {
      const summary = document.getElementById("status-summary");
      summary.textContent = `Saved: ${result.saved_paths.join(" | ")}`;
      summary.className = "good";
    }
  });
  document.getElementById("source-type").addEventListener("change", () => updateSourceTypeTip(document.getElementById("source-type").value));
  document.getElementById("seed-id").addEventListener("change", () => applySeedPaths(document.getElementById("seed-id").value.trim()));
  document.getElementById("add-data-file").addEventListener("click", () => appendListInput("data-files-list", ""));
  document.getElementById("add-legend-label").addEventListener("click", () => appendListInput("legend-labels-list", ""));
  document.getElementById("add-interaction-observation").addEventListener("click", () => appendListInput("interaction-observations-list", ""));
  document.getElementById("add-interaction").addEventListener("click", () => appendInteractionCard(nextInteractionId()));
}

async function loadSeed(seedId) {
  state.payload = await getJson(`/api/seed/${seedId}`);
  renderForm(state.payload);
  renderStatus({ ok: true, schema_errors: [], consistency_errors: [], warnings: [] });
}

function renderForm(payload) {
  const latent = payload.latent_spec;
  const review = payload.review;
  setValue("seed-id", latent.seed_id);
  setValue("source-type", latent.source_type);
  setValue("source-ref", latent.source_ref);
  setValue("review-status", latent.review_status);
  setValue("confidence", latent.confidence);
  setValue("observed-reference-image", latent.evidence_bundle.observed_reference_image);
  renderList("data-files-list", latent.evidence_bundle.data_files);
  setValue("visible-title", latent.evidence_bundle.visible_text?.title || "");
  renderList("legend-labels-list", latent.evidence_bundle.visible_text?.legend_labels || []);
  renderList("interaction-observations-list", latent.evidence_bundle.interaction_observations || []);
  setValue("data-family", latent.normalized_spec.data_spec.data_family);
  setValue("table-count", latent.normalized_spec.data_spec.table_count);
  setValue("scale-tag", latent.normalized_spec.data_spec.scale_tag);
  setValue("difficulty", latent.normalized_spec.quality_spec.difficulty);
  setValue("chart-form", latent.normalized_spec.visual_spec.chart_form);
  setValue("layout", latent.normalized_spec.visual_spec.layout);
  renderInteractions(latent.normalized_spec.interaction_spec.interactions || []);
  document.getElementById("rebuild-enabled").checked = latent.task_derivation_spec.rebuild_template.enabled;
  document.getElementById("edit-enabled").checked = latent.task_derivation_spec.edit_template.enabled;
  renderAllowedEdits(latent.task_derivation_spec.edit_template.allowed_edits || []);
  document.getElementById("render-ok").checked = review.auto_review.render_ok;
  document.getElementById("data-files-ok").checked = review.auto_review.data_files_ok;
  document.getElementById("spec-fields-ok").checked = review.auto_review.spec_fields_ok;
  document.getElementById("reviewed").checked = review.human_review.reviewed;
  setValue("reviewer", review.human_review.reviewer || "");
  setValue("semantic-match", review.human_review.semantic_match);
  setValue("interaction-match", review.human_review.interaction_match);
  setValue("review-notes", review.human_review.notes || "");
  document.getElementById("approved-for-benchmark").checked = review.final_decision.approved_for_benchmark;
  setValue("canonical-reference-image", review.final_decision.canonical_reference_image);
  setValue("canonical-reference-config", review.final_decision.canonical_reference_config || "");
  setValue("decision-note", review.final_decision.decision_note || "");
  updateSourceTypeTip(latent.source_type);
}

function syncPayloadFromForm() {
  const seedId = getValue("seed-id").trim();
  state.payload = {
    latent_spec: {
      seed_id: seedId,
      source_type: getValue("source-type"),
      source_ref: getValue("source-ref").trim(),
      review_status: getValue("review-status"),
      confidence: getValue("confidence"),
      evidence_bundle: {
        observed_reference_image: getValue("observed-reference-image").trim(),
        data_files: collectListValues("data-files-list"),
        visible_text: { title: getValue("visible-title").trim(), legend_labels: collectListValues("legend-labels-list") },
        interaction_observations: collectListValues("interaction-observations-list"),
      },
      normalized_spec: {
        data_spec: { data_family: getValue("data-family"), table_count: Number(getValue("table-count") || "1"), scale_tag: getValue("scale-tag") },
        visual_spec: { chart_form: getValue("chart-form"), layout: getValue("layout") },
        interaction_spec: { interactions: collectInteractions() },
        quality_spec: { difficulty: getValue("difficulty") },
      },
      task_derivation_spec: {
        rebuild_template: { enabled: document.getElementById("rebuild-enabled").checked },
        edit_template: { enabled: document.getElementById("edit-enabled").checked, allowed_edits: collectAllowedEdits() },
      },
    },
    review: {
      seed_id: seedId,
      auto_review: { render_ok: document.getElementById("render-ok").checked, data_files_ok: document.getElementById("data-files-ok").checked, spec_fields_ok: document.getElementById("spec-fields-ok").checked },
      human_review: {
        reviewed: document.getElementById("reviewed").checked,
        reviewer: getValue("reviewer").trim(),
        semantic_match: getValue("semantic-match"),
        interaction_match: getValue("interaction-match"),
        notes: getValue("review-notes"),
      },
      final_decision: {
        approved_for_benchmark: document.getElementById("approved-for-benchmark").checked,
        canonical_reference_image: getValue("canonical-reference-image").trim(),
        canonical_reference_config: getValue("canonical-reference-config").trim(),
        decision_note: getValue("decision-note"),
      },
    },
  };
}

function applySeedPaths(seedId) {
  if (!seedId) return;
  setValue("observed-reference-image", `artifacts/evidence/${seedId}/observed.png`);
  const dataFiles = document.querySelectorAll("#data-files-list input");
  if (dataFiles.length === 0) {
    appendListInput("data-files-list", `artifacts/evidence/${seedId}/data/table_01.xlsx`);
  } else if (!dataFiles[0].value || dataFiles[0].value.includes("/seed_")) {
    dataFiles[0].value = `artifacts/evidence/${seedId}/data/table_01.xlsx`;
  }
  setValue("canonical-reference-image", `benchmark/canonical/${seedId}/reference.png`);
  setValue("canonical-reference-config", `benchmark/canonical/${seedId}/reference_config.json`);
}

function renderList(containerId, values) {
  const container = document.getElementById(containerId);
  container.innerHTML = "";
  (values.length ? values : [""]).forEach((value) => appendListInput(containerId, value));
}

function appendListInput(containerId, value) {
  const node = document.getElementById("list-item-template").content.firstElementChild.cloneNode(true);
  node.querySelector("input").value = value;
  node.querySelector("button").addEventListener("click", () => node.remove());
  document.getElementById(containerId).appendChild(node);
}

function collectListValues(containerId) {
  return [...document.querySelectorAll(`#${containerId} input`)].map((input) => input.value.trim()).filter(Boolean);
}

function renderInteractions(interactions) {
  const container = document.getElementById("interactions-list");
  container.innerHTML = "";
  interactions.forEach((interaction) => appendInteractionCard(interaction.interaction_id, interaction));
}

function appendInteractionCard(interactionId, values = null) {
  const node = document.getElementById("interaction-card-template").content.firstElementChild.cloneNode(true);
  const defaults = values || { interaction_id: interactionId, type: "tooltip", trigger: "hover", target: "", expected_effect: "", importance: "required" };
  node.querySelector("h4").textContent = defaults.interaction_id;
  fillSelect(node.querySelector('[data-field="type"]'), ENUMS.interactionType, defaults.type);
  fillSelect(node.querySelector('[data-field="trigger"]'), ENUMS.trigger, defaults.trigger);
  fillSelect(node.querySelector('[data-field="importance"]'), ENUMS.importance, defaults.importance);
  node.querySelector('[data-field="interaction_id"]').value = defaults.interaction_id;
  node.querySelector('[data-field="target"]').value = defaults.target;
  node.querySelector('[data-field="expected_effect"]').value = defaults.expected_effect;
  node.querySelector(".delete-interaction").addEventListener("click", () => node.remove());
  node.querySelector('[data-field="interaction_id"]').addEventListener("input", (event) => { node.querySelector("h4").textContent = event.target.value || "Interaction"; });
  document.getElementById("interactions-list").appendChild(node);
}

function collectInteractions() {
  return [...document.querySelectorAll(".interaction-card")].map((card) => ({
    interaction_id: card.querySelector('[data-field="interaction_id"]').value.trim(),
    type: card.querySelector('[data-field="type"]').value,
    trigger: card.querySelector('[data-field="trigger"]').value,
    target: card.querySelector('[data-field="target"]').value.trim(),
    expected_effect: card.querySelector('[data-field="expected_effect"]').value.trim(),
    importance: card.querySelector('[data-field="importance"]').value,
  }));
}

function nextInteractionId() {
  return `int_${String(document.querySelectorAll(".interaction-card").length + 1).padStart(2, "0")}`;
}

function renderAllowedEdits(selectedValues) {
  const container = document.getElementById("allowed-edits-list");
  container.innerHTML = "";
  ENUMS.allowedEdits.forEach((value) => {
    const label = document.createElement("label");
    label.className = "inline-check";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = value;
    input.checked = selectedValues.includes(value);
    const span = document.createElement("span");
    span.textContent = value;
    label.append(input, span);
    container.appendChild(label);
  });
}

function collectAllowedEdits() {
  return [...document.querySelectorAll('#allowed-edits-list input[type="checkbox"]')].filter((input) => input.checked).map((input) => input.value);
}

function populateSelect(elementId, values) { fillSelect(document.getElementById(elementId), values, values[0]); }

function fillSelect(select, values, selectedValue) {
  select.innerHTML = "";
  values.forEach((value) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    option.selected = value === selectedValue;
    select.appendChild(option);
  });
}

function renderStatus(result) {
  const errors = [...(result.schema_errors || []), ...(result.consistency_errors || [])];
  const warnings = result.warnings || [];
  const summary = document.getElementById("status-summary");
  const errorsList = document.getElementById("status-errors");
  const warningsList = document.getElementById("status-warnings");
  errorsList.innerHTML = "";
  warningsList.innerHTML = "";
  errors.forEach((message) => errorsList.appendChild(Object.assign(document.createElement("li"), { textContent: message })));
  warnings.forEach((message) => warningsList.appendChild(Object.assign(document.createElement("li"), { textContent: message })));
  if (result.ok) {
    summary.textContent = warnings.length ? "Validation passed with warnings." : "Validation passed.";
    summary.className = warnings.length ? "warn" : "good";
  } else {
    summary.textContent = "Validation failed.";
    summary.className = "bad";
  }
}

function updateSourceTypeTip(sourceType) { document.getElementById("source-type-tip").textContent = SOURCE_TIPS[sourceType] || ""; }
function setValue(id, value) { document.getElementById(id).value = value; }
function getValue(id) { return document.getElementById(id).value; }
async function getJson(url) { const response = await fetch(url); return response.json(); }
async function postJson(url, payload) {
  const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  return response.json();
}
