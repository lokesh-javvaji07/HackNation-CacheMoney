const state = {
  selectedEventId: null,
  lastAnalysis: null,
  currentView: "analyze",
};

const VIEW_IDS = ["dashboard", "analyze", "learning", "governance", "technical"];

function getViewFromHash() {
  const hash = (window.location.hash || "#analyze").slice(1).toLowerCase();
  return VIEW_IDS.includes(hash) ? hash : "analyze";
}

function showView(viewId) {
  state.currentView = viewId;
  VIEW_IDS.forEach((id) => {
    const view = document.getElementById(`view-${id}`);
    const link = document.querySelector(`.nav-link[data-view="${id}"]`);
    if (view) {
      view.classList.toggle("view-active", id === viewId);
    }
    if (link) {
      link.classList.toggle("nav-link-active", id === viewId);
      link.setAttribute("aria-current", id === viewId ? "page" : null);
    }
  });
  window.location.hash = viewId;
}

function pretty(value) {
  return JSON.stringify(value, null, 2);
}

function setText(id, value) {
  const node = document.getElementById(id);
  if (!node) {
    return;
  }
  node.textContent = value;
}

function setJson(id, payload) {
  const node = document.getElementById(id);
  if (!node) {
    return;
  }
  node.textContent = pretty(payload);
}

async function requestJson(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const text = await response.text();
  let payload = {};
  try {
    payload = text ? JSON.parse(text) : {};
  } catch (_) {
    payload = { raw: text };
  }
  if (!response.ok) {
    const message = payload.error || `HTTP ${response.status}`;
    throw new Error(message);
  }
  return payload;
}

function formatScore(value) {
  if (typeof value !== "number" || Number.isNaN(value)) {
    return "-";
  }
  return value.toFixed(3);
}

function formatConfidence(value) {
  if (typeof value !== "number" || Number.isNaN(value)) {
    return "-";
  }
  const pct = `${(value * 100).toFixed(1)}%`;
  return `${value.toFixed(3)} (${pct})`;
}

function toTitleCase(value) {
  if (!value) {
    return "-";
  }
  const input = String(value).replace(/_/g, " ").trim().toLowerCase();
  return input.replace(/\b\w/g, (s) => s.toUpperCase());
}

function setStatusPills(health) {
  const pills = [
    `Index Docs: ${health.index_documents ?? "-"}`,
    `Learning Events: ${health.learning_events_active ?? "-"}`,
    `Published KB: ${health.published_kb_documents ?? "-"}`,
    `Schema: ${health.state_schema_version ?? "-"}`,
    `QA Prompt: ${health.qa_prompt_loaded ? "Yes" : "No"}`,
    `Tracking: ${health.qa_tracking_items ?? 0}`,
  ];
  const html = pills.map((text) => `<div class="pill">${text}</div>`).join("");
  const statusGrid = document.getElementById("statusGrid");
  if (statusGrid) statusGrid.innerHTML = html;
  const dashboardPills = document.getElementById("dashboardPills");
  if (dashboardPills) dashboardPills.innerHTML = html;
}

function setKpis(result) {
  const node = document.getElementById("analysisKpi");
  if (!node) {
    return;
  }
  if (!result || !result.answer) {
    return;
  }

  const answer = result.answer || {};
  const risk = result.risk_assessment || {};
  const qa = result.qa_summary || {};
  const items = [
    ["Status", toTitleCase(answer.status)],
    ["Confidence", formatScore(answer.confidence)],
    ["Risk Gate", toTitleCase(risk.decision)],
    ["QA Score", qa.overall_weighted_score || "-"],
  ];

  node.innerHTML = items
    .map(
      ([k, v]) => `
      <div class="kpi">
        <div class="k">${k}</div>
        <div class="v">${v}</div>
      </div>
    `,
    )
    .join("");
}

function decisionNarrative(result) {
  if (!result || !result.answer) {
    return "Run an analysis to see the recommended action.";
  }
  const answer = result.answer || {};
  const risk = result.risk_assessment || {};
  const qa = result.qa_summary || {};
  const llm = result.llm_outputs || {};
  const options = Array.isArray(answer.options) ? answer.options : [];
  const top = options[0];

  if (answer.status === "blocked") {
    return [
      "The request is blocked because the risk gate identified high-severity compliance concerns.",
      "Route this case to compliance review before any customer-facing response.",
      qa.leader_action_required ? `Leader action: ${qa.leader_action_required}.` : "",
    ]
      .filter(Boolean)
      .join(" ");
  }

  if (answer.status === "escalate") {
    const optionPart =
      options.length > 1
        ? `The system produced ${options.length} close options and requires analyst selection.`
        : top
          ? `The strongest current lead is ${top.source_type} ${top.source_id}.`
          : "No high-confidence source reached release threshold.";
    const narrative = [
      "The case is routed for human review before release.",
      optionPart,
      answer.ambiguity_reason ? `Reason: ${answer.ambiguity_reason}.` : "",
      qa.qa_recommendation ? `QA recommendation: ${qa.qa_recommendation}.` : "",
      `Risk gate: ${toTitleCase(risk.decision)}.`,
    ]
      .filter(Boolean)
      .join(" ");
    if (llm.reviewer_summary) {
      return `${llm.reviewer_summary} ${narrative}`.trim();
    }
    return narrative;
  }

  if (answer.status === "answered") {
    const sourcePart = top
      ? `Primary source selected: ${top.source_type} ${top.source_id}${top.title ? ` (${top.title})` : ""}.`
      : "A grounded source was selected from approved knowledge.";
    const shortlistPart =
      answer.selection_mode === "shortlist"
        ? `The UI still shows multiple high-similarity options for analyst confirmation.`
        : "";
    const narrative = [
      sourcePart,
      `Confidence: ${formatConfidence(answer.confidence)}.`,
      shortlistPart,
      qa.qa_recommendation ? `QA recommendation: ${qa.qa_recommendation}.` : "",
    ]
      .filter(Boolean)
      .join(" ");
    const llmSummary = llm.answer_summary && llm.answer_summary.summary;
    if (llmSummary) {
      return `${llmSummary} ${narrative}`.trim();
    }
    if (llm.customer_response) {
      return `${llm.customer_response} ${narrative}`.trim();
    }
    return narrative;
  }

  return "Analysis completed with no final decision status.";
}

function renderReferences(result) {
  const list = document.getElementById("referenceList");
  if (!list) {
    return;
  }
  list.innerHTML = "";
  const answer = (result && result.answer) || {};
  const citations = Array.isArray(answer.citations) ? answer.citations : [];
  const options = Array.isArray(answer.options) ? answer.options : [];
  const sources = citations.length ? citations : options;

  if (!sources.length) {
    const item = document.createElement("li");
    item.textContent = "No references available for this request.";
    list.appendChild(item);
    return;
  }

  sources.slice(0, 5).forEach((source, index) => {
    const li = document.createElement("li");
    const id = source.source_id || "N/A";
    const type = source.source_type || "SOURCE";
    const title = source.title ? ` - ${source.title}` : "";
    const score = typeof source.score === "number" ? ` (score ${source.score.toFixed(3)})` : "";
    li.appendChild(document.createTextNode(`${type} ${id}${title}${score}`));

    const details = source.details && String(source.details).trim();
    if (details) {
      const label = type === "TICKET_RESOLUTION" ? "How it was resolved" : type === "SCRIPT" ? "Script used" : "KB content";
      const block = document.createElement("div");
      block.className = "ref-details";
      block.setAttribute("aria-label", label);
      const heading = document.createElement("strong");
      heading.textContent = `${label}: `;
      block.appendChild(heading);
      const text = document.createElement("span");
      text.textContent = details;
      text.className = "ref-details-text";
      block.appendChild(text);
      li.appendChild(block);
    }
    list.appendChild(li);
  });
}

function learningNarrative(result) {
  if (!result) {
    return "No learning action yet.";
  }
  const answer = result.answer || {};
  const event = result.learning_event || {};
  const qa = result.qa_summary || {};

  if (event.created && event.event_id) {
    const reason = event.reason ? `Reason: ${event.reason}.` : "";
    return [
      `A learning event was created (${event.event_id}) and is now ${event.status || "PendingReview"}.`,
      reason,
      "Next step: reviewer validates the draft and publishes the approved knowledge article.",
    ]
      .filter(Boolean)
      .join(" ");
  }

  if (answer.status === "answered") {
    return "No new learning event was created because an approved knowledge path was available with sufficient confidence. Enable the case-intake checkbox to create a manual learning recommendation.";
  }

  if (answer.status === "blocked") {
    return "Knowledge updates are paused for this case until compliance review is complete.";
  }

  if (answer.status === "escalate") {
    return [
      "The case is escalated for analyst review.",
      qa.leader_action_required ? `Leader action: ${qa.leader_action_required}.` : "",
      "A learning event was not auto-created because trigger thresholds were not met.",
    ]
      .filter(Boolean)
      .join(" ");
  }

  return "No learning action yet.";
}

function renderPathComparison(result) {
  const list = document.getElementById("pathComparisonList");
  if (!list) {
    return;
  }
  list.innerHTML = "";
  const comparison = (result && result.path_comparison) || {};
  const pure = comparison.pure_rag || null;

  if (!pure) {
    const item = document.createElement("li");
    item.textContent = "No path comparison available yet.";
    list.appendChild(item);
    return;
  }

  const item = document.createElement("li");
  const sourceText = pure.top_source_id
    ? `, source ${pure.top_source_type || "SOURCE"} ${pure.top_source_id}`
    : "";
  item.textContent = `Pure RAG: ${toTitleCase(pure.status)} (${formatScore(pure.confidence)})${sourceText}`;
  list.appendChild(item);

  if (comparison && comparison.recommended_path) {
    const recItem = document.createElement("li");
    recItem.textContent = `Recommended path: ${String(comparison.recommended_path).toUpperCase()}`;
    list.appendChild(recItem);
  }
}

function setKbTitleDisplay(result) {
  const node = document.getElementById("kbTitleDisplay");
  if (!node) return;
  const event = (result && result.learning_event) || {};
  let title = (event.draft_title || "").trim();
  if (!title && result && result.answer) {
    const citations = result.answer.citations || result.answer.options || [];
    const kb = citations.find((c) => (c.source_type || "").toUpperCase() === "KB" && (c.title || "").trim());
    if (kb) title = (kb.title || "").trim();
  }
  if (title) {
    node.textContent = `Suggested KB title: ${title}`;
    node.style.display = "";
  } else {
    node.textContent = "";
    node.style.display = "none";
  }
}

function setBusinessPanels(result) {
  setText("decisionNarrative", decisionNarrative(result));
  renderReferences(result);
  setText("learningNarrative", learningNarrative(result));
  setKbTitleDisplay(result);
  renderPathComparison(result);
}

async function loadHealth() {
  const health = await requestJson("/health");
  setStatusPills(health);
}

async function loadQaPrompt() {
  const prompt = await requestJson("/qa/prompt");
  setJson("promptPanel", {
    loaded: prompt.loaded,
    checksum: prompt.checksum,
    length: prompt.length,
    tracking_items_count: prompt.tracking_items_count,
    tracking_items_sample: (prompt.tracking_items || []).slice(0, 12),
    prompt_excerpt: prompt.prompt_excerpt || "",
  });
}

function buildEventRow(event) {
  const selectedClass = state.selectedEventId === event.event_id ? "active" : "";
  const created = (event.created_at_utc || "").replace("T", " ").slice(0, 19);
  return `
    <tr data-event-id="${event.event_id}" class="${selectedClass}">
      <td>${event.event_id}</td>
      <td>${event.status || ""}</td>
      <td>${event.module || ""}</td>
      <td>${created}</td>
    </tr>
  `;
}

async function loadEvents() {
  const events = await requestJson("/learning/events?limit=40");
  const body = document.getElementById("eventsBody");
  if (!body) {
    return;
  }
  const rows = events.events || [];
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="4">No events yet.</td></tr>`;
    return;
  }
  body.innerHTML = rows.map(buildEventRow).join("");
  Array.from(body.querySelectorAll("tr[data-event-id]")).forEach((row) => {
    row.addEventListener("click", async () => {
      const eventId = row.getAttribute("data-event-id");
      await selectEvent(eventId);
    });
  });
}

async function selectEvent(eventId) {
  if (!eventId) {
    return;
  }
  state.selectedEventId = eventId;
  setText("selectedEvent", `Selected: ${eventId}`);
  await Promise.all([loadEvents(), loadEventDetail()]);
}

async function loadEventDetail() {
  if (!state.selectedEventId) {
    setJson("eventDetail", { info: "No event selected." });
    return;
  }
  const detail = await requestJson(`/learning/events/${encodeURIComponent(state.selectedEventId)}`);
  setJson("eventDetail", detail);
}

async function loadLineage() {
  const lineage = await requestJson("/learning/lineage?limit=25");
  setJson("lineagePanel", lineage);
}

function collectAnalyzePayload() {
  const forceLearning = document.getElementById("forceLearningRecommendation").checked === true;
  const payload = {
    question_text: document.getElementById("questionText").value.trim(),
    conversation_id: document.getElementById("conversationId").value.trim(),
    ticket_number: document.getElementById("ticketNumber").value.trim(),
    transcript: document.getElementById("transcript").value.trim(),
    answer_type_hint: document.getElementById("answerTypeHint").value.trim(),
    module: document.getElementById("module")?.value?.trim() || undefined,
    category: document.getElementById("category")?.value?.trim() || undefined,
    resolution: document.getElementById("resolution")?.value?.trim() || undefined,
  };
  if (forceLearning) {
    payload.force_learning_recommendation = true;
  }
  Object.keys(payload).forEach((key) => {
    if (!payload[key]) {
      delete payload[key];
    }
  });
  return payload;
}

async function runAnalyze(event) {
  event.preventDefault();
  const payload = collectAnalyzePayload();
  const result = await requestJson("/analyze", {
    method: "POST",
    body: JSON.stringify(payload),
  });

  state.lastAnalysis = result;
  setKpis(result);
  setBusinessPanels(result);

  setJson("answerPanel", result.answer || {});
  setJson("riskPanel", result.risk_assessment || {});
  setJson("qaPanel", result.qa_summary || {});
  setJson("learningPanel", result.learning_event || {});
  setJson("agentPanel", result.agent_trace || []);
  setJson("llmPanel", result.llm_outputs || {});
  setJson("pathPanel", result.path_comparison || {});

  if (result.learning_event && result.learning_event.created && result.learning_event.event_id) {
    await selectEvent(result.learning_event.event_id);
    showView("learning");
  } else {
    await loadEvents();
  }

  await loadLineage();
  await loadHealth();
}

async function reviewSelected() {
  if (!state.selectedEventId) {
    throw new Error("Select a learning event first.");
  }
  const decision = document.getElementById("reviewDecision").value;
  const actorId = document.getElementById("actorId").value.trim() || "qa_lead";
  const notes = document.getElementById("reviewNotes").value.trim();
  const payload = {
    decision,
    reviewer_id: actorId,
    review_notes: notes,
  };
  await requestJson(`/learning/events/${encodeURIComponent(state.selectedEventId)}/review`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  await Promise.all([loadEvents(), loadEventDetail(), loadLineage(), loadHealth()]);
}

function setPublishResult(response) {
  const node = document.getElementById("publishResult");
  if (!node) return;
  if (!response) {
    node.textContent = "";
    node.className = "publish-result";
    return;
  }
  const kbId = (response.lineage_record && response.lineage_record.published_kb_article_id) || "—";
  const updated = response.updated_existing_kb === true;
  node.textContent = updated
    ? `Published. Updated existing KB: ${kbId}`
    : `Published. New KB created: ${kbId}`;
  node.className = "publish-result " + (updated ? "publish-updated" : "publish-new");
}

async function publishSelected() {
  if (!state.selectedEventId) {
    throw new Error("Select a learning event first.");
  }
  const actorId = document.getElementById("actorId").value.trim() || "knowledge_admin";
  const notes = document.getElementById("reviewNotes").value.trim();
  const payload = {
    publisher_id: actorId,
    publish_notes: notes,
  };
  const response = await requestJson(`/learning/events/${encodeURIComponent(state.selectedEventId)}/publish`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  setPublishResult(response);
  await Promise.all([loadEvents(), loadEventDetail(), loadLineage(), loadHealth()]);
}

async function safeRun(action) {
  try {
    await action();
  } catch (error) {
    alert(error.message || "Request failed");
  }
}

async function refreshAll() {
  await Promise.all([loadHealth(), loadQaPrompt(), loadEvents(), loadLineage()]);
  if (state.selectedEventId) {
    await loadEventDetail();
  } else {
    setText("selectedEvent", "Selected: none");
  }
}

function installHandlers() {
  const hash = getViewFromHash();
  showView(hash);

  window.addEventListener("hashchange", () => {
    showView(getViewFromHash());
  });

  document.getElementById("analyzeForm").addEventListener("submit", (event) => {
    event.preventDefault();
    safeRun(() => runAnalyze(event));
  });
  document.getElementById("refreshBtn").addEventListener("click", () => safeRun(refreshAll));
  document.getElementById("reviewBtn").addEventListener("click", () => safeRun(reviewSelected));
  document.getElementById("publishBtn").addEventListener("click", () => safeRun(publishSelected));
}

window.addEventListener("DOMContentLoaded", async () => {
  installHandlers();
  await safeRun(refreshAll);
});
