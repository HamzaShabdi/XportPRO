(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (n, d = 2) => (Number.isFinite(Number(n)) ? Number(n).toLocaleString(undefined, { maximumFractionDigits: d }) : "—");
  const safeUrl = (v) => { try { const u = new URL(v, window.location.origin); return ["https:", "http:"].includes(u.protocol) ? u.href : ""; } catch { return ""; } };
  const istFmt = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
  const formatIST = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? esc(iso) : `${istFmt.format(d)} IST`;
  };

  let MILESTONES = [
    "Pickup",
    "Gate-In",
    "VGM Done",
    "Shipping Bill Filed",
    "LEO Granted",
    "Loaded",
    "Sailed",
    "Arrived",
  ];

  const state = {
    role: "exporter",
    partnerId: "prov-cb-01",
    partnerLang: "en",
    i18n: null,
    rules: null,
    providers: [],
    shipments: [],
    activeShipmentId: null,
    partnerShipmentId: null,
    workspace: null,
    integrations: [],
    spans: [],
    map: null,
    routeLayer: null,
    originMarker: null,
    destinationMarker: null,
    milestoneMarkers: [],
    movingMarker: null,
    animationFrame: null,
    countdownTimer: null,
    assistantChatByShipment: {},
  };

  function trRoot(key, fallback) {
    const dict = state.i18n?.[state.partnerLang] || state.i18n?.en || {};
    return dict[key] || fallback;
  }

  function trNested(section, key, fallback) {
    const dict = state.i18n?.[state.partnerLang] || state.i18n?.en || {};
    return dict?.[section]?.[key] || fallback;
  }

  function applyPartnerTranslations() {
    document.querySelectorAll("#partnerLangToggle .lang-switch-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.lang === state.partnerLang);
    });
    document.querySelectorAll("#partner-view [data-i18n]").forEach((el) => {
      const k = el.dataset.i18n;
      el.textContent = trRoot(k, el.textContent);
    });
    document.querySelectorAll("#partnerMilestoneStatusSelect option[data-i18n-ms]").forEach((opt) => {
      const raw = opt.dataset.i18nMs;
      opt.textContent = trNested("milestones", raw, raw);
    });
    document.querySelectorAll("#partnerDocTypeSelect option[data-i18n-doc]").forEach((opt) => {
      const raw = opt.dataset.i18nDoc;
      opt.textContent = trNested("doc_types", raw, opt.textContent);
    });
  }

  async function loadI18n() {
    try {
      const resp = await fetch("/static/i18n.json");
      if (resp.ok) {
        state.i18n = await resp.json();
        applyPartnerTranslations();
      }
    } catch {
      // Fall back to default English labels rendered in HTML
    }
  }

  function initFirstRunGuide() {
    const guide = $("firstRunGuide");
    if (!guide) return;
    let dismissed = false;
    try {
      dismissed = window.localStorage.getItem("xportpro_guide_dismissed") === "1";
    } catch {
      dismissed = false;
    }
    guide.hidden = dismissed;
    $("dismissFirstRunBtn")?.addEventListener("click", () => {
      guide.hidden = true;
      try {
        window.localStorage.setItem("xportpro_guide_dismissed", "1");
      } catch {
        // Ignore storage errors (private browsing / restricted storage)
      }
    });
  }

  async function loadRules() {
    try {
      const rulesData = await api("/api/rules", { roleOverride: "exporter" });
      state.rules = rulesData;
      if (Array.isArray(rulesData.milestones) && rulesData.milestones.length) {
        MILESTONES = rulesData.milestones;
      }
      if ($("rulesSourceChip")) {
        $("rulesSourceChip").textContent = rulesData.source === "rules.json" ? "rules.json active" : "Defaults active";
      }
      if ($("rulesPanelBody")) {
        const thresh = rulesData.cutoff_thresholds_hours || { amber: 24, red: 6 };
        const docs = rulesData.required_documents || {};
        const docLines = Object.entries(docs)
          .slice(0, 5)
          .map(([dest, list]) => `<div><b>${esc(dest)}:</b> ${esc((list || []).join(", "))}</div>`)
          .join("");
        $("rulesPanelBody").innerHTML = `
          <div class="rule-box">
            <strong>Cut-off Thresholds</strong>
            <span>Amber: &lt;${esc(thresh.amber)}h remaining</span>
            <span>Red: &lt;${esc(thresh.red)}h or passed</span>
          </div>
          <div class="rule-box">
            <strong>Required Docs by Destination</strong>
            ${docLines}
          </div>
          <div class="rule-box">
            <strong>Ordered Milestones (${MILESTONES.length})</strong>
            <span>${esc(MILESTONES.join(" -> "))}</span>
          </div>`;
      }
    } catch {
      if ($("rulesPanelBody")) {
        $("rulesPanelBody").innerHTML = '<span class="muted-note">Using default built-in rules.</span>';
      }
    }
  }

  async function triggerSummaryExport(format) {
    if (!state.activeShipmentId) return;
    const url = `/api/shipments/${encodeURIComponent(state.activeShipmentId)}/export?format=${encodeURIComponent(format)}`;
    const resp = await fetch(url, { headers: { "X-Actor-Role": "exporter" } });
    if (!resp.ok) throw new Error(`Export failed (${resp.status})`);
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    const ref = (state.workspace?.shipment?.reference_code || state.activeShipmentId).replace(/[^a-zA-Z0-9_-]/g, "");
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = `XportPRO-${ref}.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 1500);
  }

  function setStatus(id, text, online) {
    const el = $(id);
    if (el) el.textContent = text;
    const dot = id === "runtimeLabel" ? $("statusDot") : $("telemetryDot");
    if (dot) dot.className = `status-dot ${online ? "online" : "offline"}`;
  }

  function recordTrace(spanName, latencyMs, tokens = 0, costUsd = 0, traceId = null, note = "") {
    state.spans.unshift({ spanName, latencyMs, tokens, costUsd, traceId, note });
    state.spans = state.spans.slice(0, 10);
    const traceList = $("traceList");
    if (traceList) {
      traceList.innerHTML = state.spans.map((s) => {
        const t = s.traceId ? `trace ${esc(s.traceId.slice(0, 10))}… · ` : "";
        const tok = s.tokens ? ` · ${fmt(s.tokens, 0)} tokens` : "";
        const extra = s.note ? ` · ${esc(s.note)}` : "";
        return `<span class="trace-chip">${t}${esc(s.spanName)} · ${fmt(s.latencyMs)} ms${tok}${extra}</span>`;
      }).join("");
    }
    if ($("liveMeasurements")) {
      $("liveMeasurements").innerHTML = `
        <div class="measurement"><small>LAST STAGE LATENCY</small><strong>${fmt(latencyMs)} ms</strong><span>${esc(spanName)}</span></div>
        <div class="measurement"><small>MODEL TOKENS</small><strong>${fmt(tokens, 0)}</strong><span>Groq / fallback</span></div>
        <div class="measurement"><small>ESTIMATED MODEL COST</small><strong>$${fmt(costUsd, 6)}</strong><span>Per-request estimate</span></div>`;
    }
  }

  async function api(url, options = {}) {
    const headers = new Headers(options.headers || {});
    const role = options.roleOverride || state.role;
    headers.set("X-Actor-Role", role);
    if (role === "partner") {
      headers.set("X-Provider-Id", options.providerOverride || state.partnerId);
    }
    const resp = await fetch(url, { ...options, headers });
    const body = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(body.detail || `Request failed (${resp.status})`);
    return body;
  }

  function applyRoleVisibility() {
    document.querySelectorAll("[data-role-scope]").forEach((section) => {
      section.hidden = section.dataset.roleScope !== state.role;
    });
    document.querySelectorAll("[data-nav-scope]").forEach((link) => {
      link.hidden = link.dataset.navScope !== state.role;
    });
    document.querySelectorAll(".role-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.role === state.role);
    });
    if ($("alertBellBtn")) {
      $("alertBellBtn").hidden = state.role !== "exporter";
    }
    if (state.role === "exporter" && state.map) {
      requestAnimationFrame(() => state.map.invalidateSize());
      setTimeout(() => { if (state.map) state.map.invalidateSize(); }, 200);
    }
  }

  async function loadHealth() {
    try {
      const [h, apiH] = await Promise.all([
        api("/healthz", { roleOverride: "exporter" }),
        api("/api/health", { roleOverride: "exporter" }).catch(() => ({ db: "local_fallback" })),
      ]);
      const dbLabel = apiH.db || h.db || "local_fallback";
      setStatus("runtimeLabel", h.status === "ok" ? `XportPRO API online · DB: ${dbLabel}` : "API unavailable", h.status === "ok");
      $("modeLabel").textContent = h.llm_mode === "groq" ? "GROQ MODE" : "RULE FALLBACK";
      setStatus("telemetryLabel", h.telemetry_export_configured ? "OTLP exporter configured" : "Local OTel spans active", h.telemetry_export_configured);
      if (h.grafana_dashboard_url && safeUrl(h.grafana_dashboard_url)) {
        $("grafanaLink").href = safeUrl(h.grafana_dashboard_url);
        $("grafanaLink").hidden = false;
        $("grafanaUnavailable").hidden = true;
      }
    } catch {
      setStatus("runtimeLabel", "API offline", false);
      $("modeLabel").textContent = "OFFLINE";
    }
  }

  function showVerifiedDetails(provider) {
    const panel = $("verifiedDetailPanel");
    const v = provider.verification || {};
    $("verifiedPanelTitle").textContent = `${provider.name} · Compliance Profile`;
    $("verifiedPanelBody").innerHTML = `
      <div class="verified-kv"><small>IEC Status</small><strong>${esc(v.iec_status || "Verified")}</strong></div>
      <div class="verified-kv"><small>GST Status</small><strong>${esc(v.gst_status || "Active")}</strong></div>
      <div class="verified-kv"><small>Licence Number</small><strong>${esc(v.licence_number || "Registered")}</strong></div>
      <div class="verified-kv"><small>Verified By</small><strong>${esc(v.verified_by || "DGFT / CBIC")}</strong></div>
      <div class="verified-kv"><small>Verified Date</small><strong>${esc(v.verified_date || "2026-10-01")}</strong></div>`;
    panel.hidden = false;
    panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  $("closeVerifiedPanel")?.addEventListener("click", () => {
    $("verifiedDetailPanel").hidden = true;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("verifiedDetailPanel") && !$("verifiedDetailPanel").hidden) {
      $("verifiedDetailPanel").hidden = true;
    }
  });

  async function loadProviders() {
    const params = new URLSearchParams();
    const cat = $("filterCategory")?.value;
    const lane = $("filterLane")?.value?.trim();
    const cargo = $("filterCargo")?.value?.trim();
    if (cat && cat !== "all") params.set("category", cat);
    if (lane) params.set("lane", lane);
    if (cargo) params.set("cargo", cargo);
    const data = await api(`/api/providers?${params.toString()}`, { roleOverride: "exporter" });
    state.providers = data.providers || [];
    renderProviderDirectory();
    if (!cat || cat === "all") {
      populateProviderSelects(state.providers);
      await loadPartnerPortal();
    }
  }

  function populateProviderSelects(providers) {
    const opts = providers.map((p) => `<option value="${esc(p.id)}">${esc(p.name)} (${esc(p.category.replace("_", " "))})</option>`).join("");
    ["taskProviderSelect", "partnerIdentitySelect", "apiPushProviderSelect", "csvProviderSelect"].forEach((id) => {
      const el = $(id);
      if (el) {
        const prev = el.value;
        el.innerHTML = opts;
        if (prev && [...el.options].some((o) => o.value === prev)) {
          el.value = prev;
        } else if (id === "partnerIdentitySelect" && [...el.options].some((o) => o.value === state.partnerId)) {
          el.value = state.partnerId;
        }
      }
    });
  }

  function renderProviderDirectory() {
    const grid = $("providerDirectoryGrid");
    if (!grid) return;
    if (!state.providers.length) {
      grid.innerHTML = '<p class="muted-note">No providers match these filters. Clear lane or cargo filters to see all stakeholders.</p>';
      return;
    }
    grid.innerHTML = state.providers.map((p) => {
      const mode = (p.integration_mode || "magic_link").replace("_", " ").toUpperCase();
      return `
        <article class="provider-card">
          <div class="card-top">
            <div>
              <h3>${esc(p.name)}</h3>
              <span class="muted-note">${esc(p.category.replace("_", " ").toUpperCase())} · ${esc(p.city)}</span>
            </div>
            <button type="button" class="meta-chip ok verified-badge-btn" data-vpid="${esc(p.id)}" title="Click to view IEC, GST &amp; licence details">
              ${p.verified ? "Verified ✓" : "Pending"} · ★ ${fmt(p.rating, 1)}
            </button>
          </div>
          <div class="tag-row">${(p.trade_lanes || []).map((l) => `<span class="tag">${esc(l)}</span>`).join("")}</div>
          <div class="tag-row">${(p.cargo_types || []).map((c) => `<span class="tag">${esc(c)}</span>`).join("")}</div>
          <div class="card-top" style="margin-top:auto;padding-top:8px">
            <span class="meta-chip">${esc(mode)}</span>
            <button type="button" class="quiet-button assign-from-dir" data-pid="${esc(p.id)}" data-pname="${esc(p.name)}">Assign to Shipment</button>
          </div>
        </article>`;
    }).join("");

    grid.querySelectorAll(".verified-badge-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const prov = state.providers.find((x) => x.id === btn.dataset.vpid);
        if (prov) showVerifiedDetails(prov);
      });
    });

    grid.querySelectorAll(".assign-from-dir").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!state.activeShipmentId) return;
        await assignTaskToShipment(btn.dataset.pid, `Coordinate ${btn.dataset.pname} operations`);
      });
    });
  }

  function renderMatchCards(matches, metaLabel = "") {
    if ($("matchMetaChip") && metaLabel) $("matchMetaChip").textContent = metaLabel;
    const grid = $("matchCardsGrid");
    if (!grid) return;
    if (!matches || !matches.length) {
      grid.innerHTML = '<p class="muted-note">Submit a Shipment &amp; RFQ above to generate AI-ranked stakeholder recommendations.</p>';
      return;
    }
    grid.innerHTML = matches.map((m) => {
      const prov = m.provider || state.providers.find((p) => p.id === m.provider_id) || { name: m.provider_id, city: "", rating: 4.5, trade_lanes: [] };
      const b = m.score_breakdown;
      const breakdownText = b
        ? `Lane ${b.trade_lane}/30 · Cargo ${b.cargo_type}/25 · Category ${b.service_category}/20 · Rating ${b.rating}/15 · Proximity ${b.location_proximity}/10`
        : "Transparent match score";
      return `
        <article class="match-card">
          <div class="card-top">
            <div>
              <h3>#${m.rank} ${esc(prov.name)}</h3>
              <span class="muted-note">${esc(prov.city)} · ★ ${fmt(prov.rating, 1)}</span>
            </div>
            <span class="score-pill">${m.score}/100 · ${esc(m.confidence)}</span>
          </div>
          <p style="margin:0;font-size:12px;color:#d6ebe2">${esc(m.reason)}</p>
          <span class="muted-note">${esc(breakdownText)}</span>
          <div class="tag-row">${(prov.trade_lanes || []).map((l) => `<span class="tag">${esc(l)}</span>`).join("")}</div>
          <button type="button" class="analyze-button assign-match-btn" data-pid="${esc(m.provider_id)}" data-pname="${esc(prov.name)}">Assign</button>
        </article>`;
    }).join("");

    grid.querySelectorAll(".assign-match-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        b.disabled = true;
        const orig = b.textContent;
        b.textContent = "Assigning…";
        try {
          await assignTaskToShipment(b.dataset.pid, `Execute matched service with ${b.dataset.pname}`);
          b.textContent = "Assigned ✓";
        } catch {
          b.disabled = false;
          b.textContent = orig;
        }
      });
    });
  }

  async function loadShipments(selectId = null) {
    const data = await api("/api/shipments", { roleOverride: "exporter" });
    state.shipments = data.shipments || [];
    $("shipmentCountBadge").textContent = `${state.shipments.length} shipment${state.shipments.length === 1 ? "" : "s"}`;
    if (selectId) state.activeShipmentId = selectId;
    else if (!state.activeShipmentId && state.shipments.length) state.activeShipmentId = state.shipments[0].id;

    const shipOpts = state.shipments.map((s) => `<option value="${esc(s.id)}">${esc(s.reference_code)} (${esc(s.origin_port)} → ${esc(s.destination_port)})</option>`).join("");
    if ($("apiPushShipmentSelect")) $("apiPushShipmentSelect").innerHTML = shipOpts;

    $("shipmentSelectorList").innerHTML = state.shipments.map((s) => `
      <button type="button" class="shipment-item ${s.id === state.activeShipmentId ? "active" : ""}" data-sid="${esc(s.id)}">
        <span class="shipment-item-top">
          <span>${esc(s.reference_code)} · ${esc(s.origin_port)} → ${esc(s.destination_port)}</span>
          <span class="meta-chip ok">${esc(s.status)}</span>
        </span>
        <small>${esc(s.exporter_name)} · ${esc(s.cargo_type)} · ${esc(s.container_count)}</small>
      </button>`).join("");

    $("shipmentSelectorList").querySelectorAll(".shipment-item").forEach((btn) => {
      btn.addEventListener("click", () => selectShipment(btn.dataset.sid));
    });

    if (state.activeShipmentId) await loadWorkspace(state.activeShipmentId);
    await loadAllAlertsSummary();
  }

  async function selectShipment(shipmentId) {
    state.activeShipmentId = shipmentId;
    $("shipmentSelectorList").querySelectorAll(".shipment-item").forEach((b) => b.classList.toggle("active", b.dataset.sid === shipmentId));
    await loadWorkspace(shipmentId);
    $("workspace").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function loadAllAlertsSummary() {
    const data = await api("/api/notifications", { roleOverride: "exporter" });
    const open = (data.notifications || []).filter((n) => !n.acknowledged);
    $("alertBellCount").textContent = String(open.length);
    $("dashAlertBadge").textContent = `${open.length} open`;
    $("dashAlertsList").innerHTML = open.slice(0, 4).map((n) => `
      <div class="list-card">
        <div class="list-card-top">
          <strong>${esc(n.title)}</strong>
          <span class="meta-chip ${n.severity === "critical" ? "alert" : "warn"}">${esc(n.trigger_type.replace("_", " "))}</span>
        </div>
        <span class="muted-note">${esc(n.message)}</span>
      </div>`).join("") || '<span class="muted-note">No unacknowledged exceptions.</span>';
  }

  async function loadImpact() {
    try {
      const m = await api("/api/impact", { roleOverride: "exporter" });
      if ($("impactCutoffs")) $("impactCutoffs").textContent = String(m.cutoffs_caught ?? 0);
      if ($("impactResolved")) $("impactResolved").textContent = String(m.alerts_resolved ?? 0);
      if ($("impactMessages")) $("impactMessages").textContent = String(m.messages_count ?? 0);
      if ($("impactDocsVersioned")) $("impactDocsVersioned").textContent = String(m.documents_versioned ?? 0);
    } catch {
      // Keep UI usable if impact metrics fail
    }
  }

  function startHealthCountdown(nextCutoff, simulatedOffsetHours = 0) {
    if (state.countdownTimer) clearInterval(state.countdownTimer);
    const el = $("healthCountdown");
    if (!el) return;
    if (!nextCutoff || !nextCutoff.cutoff_at) {
      el.textContent = "⏰ All tracked cut-offs satisfied";
      return;
    }
    const targetMs = new Date(nextCutoff.cutoff_at).getTime();
    const offsetMs = Number(simulatedOffsetHours || 0) * 3600 * 1000;
    const renderTick = () => {
      const diffSec = Math.round((targetMs - (Date.now() + offsetMs)) / 1000);
      const absSec = Math.abs(diffSec);
      const h = Math.floor(absSec / 3600);
      const m = Math.floor((absSec % 3600) / 60);
      if (diffSec >= 0) {
        el.textContent = `⏰ ${nextCutoff.label} in ${h}h ${m}m`;
      } else {
        el.textContent = `⏰ ${nextCutoff.label} passed ${h}h ${m}m ago`;
      }
    };
    renderTick();
    state.countdownTimer = setInterval(renderTick, 1000);
  }

  async function loadHealthCard(shipmentId) {
    if (!shipmentId || !$("shipmentHealthCard")) return;
    const h = await api(`/api/shipments/${encodeURIComponent(shipmentId)}/health`, { roleOverride: "exporter" });
    const badge = $("healthStatusBadge");
    const statusText = h.status === "green" ? "Healthy" : h.status === "amber" ? "Needs Attention" : "Critical";
    badge.className = `health-badge ${esc(h.status)}`;
    badge.textContent = `${h.score}/100 - ${statusText}`;

    const notice = $("healthDemoNotice");
    if (h.simulated_offset_hours > 0) {
      notice.hidden = false;
      notice.textContent = `Demo clock simulated +${h.simulated_offset_hours}h ahead of current IST time.`;
    } else {
      notice.hidden = true;
    }

    startHealthCountdown(h.next_cutoff, h.simulated_offset_hours);

    const list = $("healthCausesList");
    const causes = h.causes || [];
    if (!causes.length) {
      list.innerHTML = '<span class="muted-note">No health issues detected. All documents, tasks, and cut-offs are on track.</span>';
      return;
    }

    list.innerHTML = causes.map((c, idx) => `
      <div class="list-card">
        <div class="list-card-top">
          <strong>${esc(c.text)}</strong>
          <span class="meta-chip ${c.severity === "red" ? "alert" : "warn"}">${esc(c.severity.toUpperCase())} · ${esc(c.owner)}</span>
        </div>
        <div class="list-card-actions">
          <button type="button" class="health-act-btn big-action" data-act="nudge" data-idx="${idx}">Nudge Stakeholder</button>
          <button type="button" class="health-act-btn big-action" data-act="request_doc" data-idx="${idx}">Request Document</button>
          <button type="button" class="health-act-btn big-action" data-act="reassign" data-idx="${idx}">Reassign Task</button>
        </div>
      </div>`).join("");

    list.querySelectorAll(".health-act-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const cause = causes[Number(btn.dataset.idx)];
        const act = btn.dataset.act;
        if (act === "nudge") {
          await api("/api/notifications", {
            method: "POST",
            roleOverride: "exporter",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              shipment_id: shipmentId,
              trigger_type: "unacknowledged_task",
              severity: cause.severity === "red" ? "critical" : "warning",
              title: "Exporter Nudge Sent to Stakeholder",
              message: `Action requested: ${cause.text}`,
            }),
          });
          await loadWorkspace(shipmentId);
        } else if (act === "request_doc") {
          await api("/api/messages", {
            method: "POST",
            roleOverride: "exporter",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              shipment_id: shipmentId,
              sender_role: "exporter",
              sender_name: state.workspace?.shipment?.exporter_name || "Exporter",
              body: `Document request: Please upload pending item (${cause.text}) into the Document Vault.`,
              is_query: false,
            }),
          });
          await loadWorkspace(shipmentId);
        } else if (act === "reassign") {
          const titleInput = $("assignTaskForm")?.querySelector('input[name="title"]');
          if (titleInput) {
            titleInput.value = `Reassigned: ${cause.text.slice(0, 70)}`;
            $("assignTaskForm").scrollIntoView({ behavior: "smooth", block: "center" });
            titleInput.focus();
          }
        }
      });
    });
  }

  async function loadWorkspace(shipmentId) {
    const ws = await api(`/api/shipments/${encodeURIComponent(shipmentId)}`, { roleOverride: "exporter" });
    state.workspace = ws;
    const s = ws.shipment;
    $("workspaceTitle").textContent = `${s.reference_code} · ${s.origin_port} → ${s.destination_port}`;
    $("workspaceSubtitle").textContent = `${s.exporter_name} · ${s.cargo_type} (${s.container_count})`;
    const revNote = s.revised_etd_cutoff ? ` (Orig ETD: ${s.original_etd_cutoff} -> Rev: ${s.revised_etd_cutoff})` : "";
    $("workspaceCutoffs").textContent = `SI Cut-off: ${s.si_cutoff} · VGM Cut-off: ${s.vgm_cutoff} · ETD: ${s.etd_cutoff}${revNote}`;

    const awardedProvider = s.selected_provider_id
      ? (state.providers.find((p) => p.id === s.selected_provider_id)?.name || s.selected_provider_id)
      : null;
    const awardedChip = s.selected_price
      ? `<span class="meta-chip ok">Awarded: ${esc(awardedProvider)} · ${esc(s.selected_currency)} ${fmt(s.selected_price, 0)} · ${s.selected_transit_days}d</span>`
      : "";
    $("workspaceHeaderBadges").innerHTML = `
      <span class="meta-chip ok">${esc(s.status)}</span>
      ${awardedChip}
      <span class="meta-chip">${ws.tasks.length} tasks</span>
      <span class="meta-chip">${ws.documents.length} docs</span>`;

    renderMatchCards(
      ws.matches || [],
      ws.matches?.length ? `${ws.matches[0].model || "groq"} · Recommended` : "Awaiting match",
    );

    const trackingPath = s.tracking_token ? `/track/${s.tracking_token}` : "#workspace";
    if ($("openTrackingLink")) $("openTrackingLink").href = trackingPath;
    if ($("copyTrackingLinkBtn")) {
      $("copyTrackingLinkBtn").dataset.trackUrl = `${window.location.origin}${trackingPath}`;
      $("copyTrackingLinkBtn").textContent = "🔗 Copy Tracking Link";
    }

    renderMilestoneTimeline(s.status, ws.milestones);
    renderReversePlan(ws.reverse_plan);
    renderDetentionDemurrage(ws.detention_demurrage);
    renderDisruptions(ws.disruptions || []);
    renderTasks(ws.tasks);
    renderDocuments(ws.documents);
    renderMessages(ws.messages);
    renderShipmentAlerts(ws.notifications);
    renderAuditLogs(ws.audit_logs || [], "workspaceAuditList", "auditCountChip");
    renderAssistantChat(s.id);
    await Promise.all([
      loadRiskBox(s.id),
      loadQuotesComparison(s.id, ws.quotes || [], ws.quote_history || []),
      loadDocumentCheck(s.id),
      loadHealthCard(s.id),
      loadImpact(),
      loadTracking(s.destination_port, s.id),
      loadPartnerPortal(),
    ]);
  }

  function renderReversePlan(plan) {
    const list = $("reversePlanList");
    const banner = $("reversePlanOutdatedBanner");
    if (!list) return;
    if (banner) banner.hidden = !(plan && plan.out_of_date);
    const steps = plan?.steps || [];
    if (!steps.length) {
      list.innerHTML = '<span class="muted-note">No reverse plan generated yet.</span>';
      return;
    }
    list.innerHTML = steps.map((st) => {
      const chipCls = st.completed ? "ok" : st.overdue ? "alert" : st.has_task ? "" : "warn";
      const chipLabel = st.completed ? "Done ✓" : st.overdue ? "Overdue" : st.has_task ? "Task Assigned" : "Pending";
      return `
        <div class="list-card">
          <div class="list-card-top">
            <strong>${esc(st.label)}</strong>
            <span class="meta-chip ${chipCls}">${esc(chipLabel)}</span>
          </div>
          <span class="muted-note">Due: ${esc(st.due_at_ist)} · Owner role: <b>${esc(st.owner_role === "partner" ? "stakeholder" : st.owner_role)}</b>${st.task_owner ? ` · Stakeholder: ${esc(st.task_owner)}` : ""}</span>
        </div>`;
    }).join("");
  }

  function renderDetentionDemurrage(dd) {
    const list = $("detentionClocksList");
    const badge = $("ddOverallBadge");
    if (!list || !dd) return;
    if (badge) {
      badge.className = `meta-chip ${dd.overall_status === "red" ? "alert" : dd.overall_status === "amber" ? "warn" : "ok"}`;
      badge.textContent = dd.overall_status.toUpperCase();
    }
    if ($("ddOriginFreeInput")) $("ddOriginFreeInput").value = dd.origin?.free_days_total ?? 5;
    if ($("ddDestFreeInput")) $("ddDestFreeInput").value = dd.destination?.free_days_total ?? 7;
    if ($("ddOriginChargeInput") && dd.origin?.daily_charge_estimate != null) $("ddOriginChargeInput").value = dd.origin.daily_charge_estimate;
    if ($("ddDestChargeInput") && dd.destination?.daily_charge_estimate != null) $("ddDestChargeInput").value = dd.destination.daily_charge_estimate;

    const clocks = [dd.origin, dd.destination].filter(Boolean);
    list.innerHTML = `<div class="dd-card-grid">${clocks.map((c) => {
      const cls = !c.started ? "" : c.status === "red" ? "alert" : c.status === "amber" ? "warn" : "ok";
      const stLabel = !c.started ? `Starts at ${c.start_milestone}` : `${c.status.toUpperCase()} · ${c.free_days_left >= 0 ? `${fmt(c.free_days_left, 1)}d left` : `${fmt(Math.abs(c.free_days_left), 1)}d over`}`;
      const estLine = c.daily_charge_estimate != null
        ? `Estimate rate: ${esc(c.currency)} ${fmt(c.daily_charge_estimate, 0)}/day (estimate)${c.estimated_accrued > 0 ? ` · Est. accrued: ${esc(c.currency)} ${fmt(c.estimated_accrued, 0)}` : ""}`
        : "Optional daily charge estimate not set";
      return `
        <div class="list-card">
          <div class="list-card-top">
            <strong>${esc(c.label)}</strong>
            <span class="meta-chip ${cls}">${esc(stLabel)}</span>
          </div>
          <span class="muted-note">Free days: ${c.free_days_total}d · ${c.started ? `Started at ${esc(c.started_at_ist)} (${c.start_milestone})` : `Waiting for ${esc(c.start_milestone)} milestone`}</span>
          <span class="muted-note">${estLine}</span>
        </div>`;
    }).join("")}</div>`;
  }

  function renderDisruptions(disruptions) {
    const panel = $("disruptionPlaybookPanel");
    if (!panel) return;
    if (!disruptions || !disruptions.length) {
      panel.hidden = true;
      panel.innerHTML = "";
      return;
    }
    const pb = disruptions[0];
    const sid = state.activeShipmentId;
    const c = pb.proposed_cutoffs || {};
    const srcTag = pb.summary_source === "ai" ? '<span class="meta-chip ok">AI summary</span>' : '<span class="meta-chip warn">Rule-based</span>';
    panel.hidden = false;
    panel.innerHTML = `
      <div class="ws-panel-head">
        <h3>🚨 Disruption Playbook · ${esc(pb.label)} (+${pb.delay_hours}h)</h3>
        <div style="display:flex;gap:8px;align-items:center">
          ${srcTag}
          <span class="meta-chip ${pb.cutoffs_confirmed ? "ok" : "alert"}">${pb.cutoffs_confirmed ? "Cut-offs Confirmed ✓" : "Cut-offs Pending Confirmation"}</span>
        </div>
      </div>
      <div class="quote-rec-box">${esc(pb.summary)}</div>
      <div class="playbook-grid">
        <div class="list-card">
          <strong>Original vs Revised Schedule (IST)</strong>
          <span class="muted-note">Original ETD: ${esc(pb.original_etd)} -> <b>Revised ETD: ${esc(pb.revised_etd)}</b></span>
          <span class="muted-note">Original ETA: ${esc(pb.original_eta)} -> <b>Revised ETA: ${esc(pb.revised_eta)}</b></span>
          <span class="muted-note">Buyer Tracking Link Advisory updated (delay only; zero costs/docs exposed).</span>
          <span class="muted-note">Notified assigned stakeholders: ${esc((pb.notified_partners || []).join(", ") || "All assigned stakeholders")}</span>
        </div>
        <form id="confirmCutoffsForm" class="list-card" data-pbid="${esc(pb.id)}">
          <strong>Proposed Shifted Cut-offs (Edit &amp; Confirm before saving)</strong>
          <label class="muted-note">Proposed SI Cut-off (was ${esc(c.original_si || "-")})
            <input name="si_cutoff" value="${esc(c.confirmed_si || c.proposed_si || "")}" required>
          </label>
          <label class="muted-note">Proposed VGM Cut-off (was ${esc(c.original_vgm || "-")})
            <input name="vgm_cutoff" value="${esc(c.confirmed_vgm || c.proposed_vgm || "")}" required>
          </label>
          <label class="muted-note">Proposed Gate-In Cut-off (was ${esc(c.original_gate_in || "-")})
            <input name="gate_in_cutoff" value="${esc(c.confirmed_gate_in || c.proposed_gate_in || "")}" required>
          </label>
          <button type="submit" class="analyze-button">Confirm &amp; Save Shifted Cut-offs</button>
        </form>
      </div>
      <div class="playbook-grid">
        <div class="stack-list">
          <strong>Rule-Based Action Checklist</strong>
          ${(pb.actions || []).map((a, idx) => `
            <div class="list-card">
              <div class="list-card-top">
                <span>${esc(a.step)}</span>
                <span class="meta-chip">${esc(a.owner_role === "partner" ? "stakeholder" : a.owner_role)}</span>
              </div>
              <div class="list-card-actions">
                <button type="button" class="pb-task-btn" data-idx="${idx}">Create Task</button>
                <button type="button" class="pb-msg-btn" data-idx="${idx}">Post in Thread</button>
              </div>
            </div>`).join("")}
        </div>
        <div class="stack-list">
          <strong>Directory Suggestions · Backup Providers (Ranked by Match Score)</strong>
          ${(pb.backup_suggestions || []).map((b) => `
            <div class="list-card">
              <div class="list-card-top">
                <strong>${esc(b.provider_name)}</strong>
                <span class="meta-chip ok">Score ${b.score}/100 · Directory suggestion</span>
              </div>
              <span class="muted-note">${esc(b.category.replace("_", " "))} · ${esc(b.city)} · ★ ${fmt(b.rating, 1)}</span>
              <span class="muted-note">${esc(b.reason)}</span>
              <div class="list-card-actions">
                <button type="button" class="pb-backup-btn" data-pid="${esc(b.provider_id)}" data-pname="${esc(b.provider_name)}">Assign as backup</button>
              </div>
            </div>`).join("") || '<span class="muted-note">No alternate directory providers matched.</span>'}
        </div>
      </div>`;

    $("confirmCutoffsForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      await api(`/api/shipments/${encodeURIComponent(sid)}/disruption-playbook/${encodeURIComponent(pb.id)}/confirm-cutoffs`, {
        method: "POST",
        roleOverride: "exporter",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(fd),
      });
      await loadWorkspace(sid);
    });

    panel.querySelectorAll(".pb-task-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const act = pb.actions[Number(btn.dataset.idx)];
        const fallbackProv = state.providers.find((p) => p.category === act.provider_category) || state.providers[0];
        if (!fallbackProv) return;
        await assignTaskToShipment(fallbackProv.id, `[Playbook] ${act.step}`);
      });
    });

    panel.querySelectorAll(".pb-msg-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const act = pb.actions[Number(btn.dataset.idx)];
        await api("/api/messages", {
          method: "POST",
          roleOverride: "exporter",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            shipment_id: sid,
            sender_role: "exporter",
            sender_name: state.workspace?.shipment?.exporter_name || "Exporter",
            body: `[Disruption Action · ${pb.label}] (${act.owner_role}): ${act.step}`,
            is_query: false,
          }),
        });
        await loadWorkspace(sid);
      });
    });

    panel.querySelectorAll(".pb-backup-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await assignTaskToShipment(btn.dataset.pid, `Backup ${pb.label} support · ${btn.dataset.pname}`);
      });
    });
  }

  function renderAssistantChat(shipmentId) {
    const list = $("assistantChatList");
    if (!list) return;
    const history = state.assistantChatByShipment[shipmentId] || [];
    if (!history.length) {
      list.innerHTML = '<span class="muted-note">Ask a question or click a suggested chip above (e.g., "Why delayed?").</span>';
      return;
    }
    list.innerHTML = history.map((item) => {
      if (item.role === "user") {
        return `<div class="assistant-bubble user"><div class="msg-meta"><strong>You</strong><span>${esc(formatIST(item.at))}</span></div><div>${esc(item.text)}</div></div>`;
      }
      const tag = item.source === "ai" ? '<span class="meta-chip ok">AI</span>' : '<span class="meta-chip warn">Rule-based</span>';
      const basedOn = item.used_facts?.length ? `<div class="assistant-facts">Based on: ${esc(item.used_facts.join(" · "))}</div>` : "";
      return `
        <div class="assistant-bubble">
          <div class="msg-meta"><strong>XportPRO Assistant</strong>${tag}</div>
          <div class="assistant-answer">${esc(item.text)}</div>
          ${basedOn}
        </div>`;
    }).join("");
    list.scrollTop = list.scrollHeight;
  }

  async function askAssistant(message) {
    const sid = state.activeShipmentId;
    if (!sid || !message.trim()) return;
    const history = state.assistantChatByShipment[sid] || [];
    history.push({ role: "user", text: message.trim(), at: new Date().toISOString() });
    state.assistantChatByShipment[sid] = history;
    renderAssistantChat(sid);

    const btn = $("assistantSendBtn");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/assistant/chat", {
        method: "POST",
        roleOverride: "exporter",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ shipment_id: sid, message: message.trim() }),
      });
      history.push({
        role: "assistant",
        text: res.answer,
        used_facts: res.used_facts || [],
        source: res.source || "rules",
      });
      recordTrace("span.assistant_chat", res.latency_ms || 0, 0, 0, res.trace_id, res.source);
    } catch (err) {
      history.push({
        role: "assistant",
        text: `Could not answer right now: ${err.message}`,
        used_facts: [],
        source: "rules",
      });
    } finally {
      if (btn) btn.disabled = false;
      renderAssistantChat(sid);
    }
  }

  async function loadDocumentCheck(shipmentId) {
    const list = $("docCheckList");
    if (!shipmentId || !list) return;
    try {
      const res = await api(`/api/shipments/${encodeURIComponent(shipmentId)}/documents/check`, { roleOverride: "exporter" });
      const issues = res.issues || [];
      if (!issues.length) {
        list.innerHTML = '<div class="list-card"><strong style="color:#bff5dc">All documents look consistent ✓</strong><span class="muted-note">No missing docs, weight mismatches, or outdated shared versions found.</span></div>';
        return;
      }
      list.innerHTML = issues.map((issue, idx) => `
        <div class="list-card">
          <div class="list-card-top">
            <strong>${esc(issue.document)}</strong>
            <span class="meta-chip ${issue.severity === "red" ? "alert" : "warn"}">${esc(issue.severity.toUpperCase())}</span>
          </div>
          <span class="muted-note">${esc(issue.problem)}</span>
          <span class="muted-note">Fix: ${esc(issue.suggested_fix)}</span>
          <div class="list-card-actions">
            <button type="button" class="doc-fix-btn" data-idx="${idx}">${issue.action_type === "message" ? "Message Owner" : "Upload Fix"}</button>
          </div>
        </div>`).join("");

      list.querySelectorAll(".doc-fix-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const issue = issues[Number(btn.dataset.idx)];
          if (issue.action_type === "message") {
            await api("/api/messages", {
              method: "POST",
              roleOverride: "exporter",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                shipment_id: shipmentId,
                sender_role: "exporter",
                sender_name: state.workspace?.shipment?.exporter_name || "Exporter",
                body: `Document Check action needed (${issue.document}): ${issue.suggested_fix}`,
                is_query: false,
              }),
            });
            await loadWorkspace(shipmentId);
          } else {
            const docSel = $("uploadDocForm")?.querySelector('select[name="doc_type"]');
            if (docSel && issue.doc_type) docSel.value = issue.doc_type;
            $("uploadDocForm")?.scrollIntoView({ behavior: "smooth", block: "center" });
            $("uploadDocForm")?.querySelector('input[name="filename"]')?.focus();
          }
        });
      });
    } catch {
      list.innerHTML = '<span class="muted-note">Document check unavailable.</span>';
    }
  }

  async function loadQuotesComparison(shipmentId, fallbackQuotes = [], quoteHistory = []) {
    const recBox = $("quotesRecommendationBox");
    try {
      const cmp = await api(`/api/shipments/${encodeURIComponent(shipmentId)}/quotes/compare`, { roleOverride: "exporter" });
      if (recBox) {
        if (cmp.quotes?.length) {
          const srcTag = cmp.source === "ai" ? '<span class="meta-chip ok">AI</span>' : '<span class="meta-chip warn">Rule-based</span>';
          recBox.hidden = false;
          recBox.innerHTML = `
            <div class="list-card-top">
              <strong>Recommendation (Risk: ${esc(String(cmp.risk_status || "").toUpperCase())})</strong>
              ${srcTag}
            </div>
            <div>${esc(cmp.recommendation)}</div>
            <span class="muted-note">Scoring: ${esc(cmp.formula)}</span>`;
        } else {
          recBox.hidden = true;
        }
      }
      renderQuotes(cmp.quotes?.length ? cmp.quotes : fallbackQuotes, cmp.quote_history || quoteHistory);
    } catch {
      if (recBox) recBox.hidden = true;
      renderQuotes(fallbackQuotes, quoteHistory);
    }
  }

  async function loadRiskBox(shipmentId) {
    const box = $("workspaceRiskBox");
    if (!shipmentId || !box) return;
    try {
      const r = await api(`/api/shipments/${encodeURIComponent(shipmentId)}/risk`, { roleOverride: "exporter" });
      box.hidden = false;
      const badge = $("workspaceRiskBadge");
      badge.className = `risk-badge ${esc(r.status)}`;
      badge.textContent = `RISK · ${r.status.toUpperCase()} · ${r.score}/100`;
      const headerBadge = $("workspaceHeaderBadges");
      if (headerBadge && !headerBadge.querySelector(".risk-badge")) {
        headerBadge.insertAdjacentHTML("afterbegin", `<span class="risk-badge ${esc(r.status)}">Risk ${r.score}/100</span>`);
      }
      const list = $("workspaceRiskCauses");
      const causes = r.causes || [];
      $("workspaceRiskSummary").textContent = causes.length
        ? `${causes.length} rule-based risk cause(s) detected`
        : "No active risk causes";
      list.innerHTML = causes.map((c) => `
        <li>
          <strong>[${esc(c.severity.toUpperCase())}]</strong> ${esc(c.text)}
          <small>Owner: ${esc(c.owner)} · Action: ${esc(c.suggested_action)} · Evidence: ${esc((c.evidence || []).join("; "))}</small>
        </li>`).join("");
    } catch {
      box.hidden = true;
    }
  }

  function renderMilestoneTimeline(currentStatus, milestones) {
    $("trackingStatus").textContent = currentStatus;
    const currentIdx = Math.max(0, MILESTONES.indexOf(currentStatus));
    const stepsEl = $("milestoneTimelineSteps");
    if (stepsEl) {
      // Exporter views milestone progress (partners update milestones).
      stepsEl.innerHTML = MILESTONES.map((step, idx) => {
        const cls = idx < currentIdx ? "complete" : idx === currentIdx ? "active" : "";
        return `<span class="milestone-step ${cls}" style="cursor:default">${idx + 1}. ${esc(step)}</span>`;
      }).join("");
    }

    $("milestoneHistoryList").innerHTML = (milestones || []).slice().reverse().map((m) => `
      <div class="list-card">
        <div class="list-card-top">
          <strong>${esc(m.status)} · ${esc(m.location)}</strong>
          <span class="meta-chip">${esc(m.source)} · ${esc(m.provider_name)}</span>
        </div>
        <span class="muted-note">${esc(m.note)}</span>
      </div>`).join("");
  }

  function drawTrackingMap(data) {
    const mapEl = $("tracking-map");
    if (!window.L) {
      mapEl.innerHTML = '<p class="muted-note" style="padding:18px">Map library unavailable offline.</p>';
      return;
    }
    const origin = data.origin.map(Number);
    const dest = data.destination.map(Number);
    if (!state.map) {
      state.map = L.map(mapEl, { scrollWheelZoom: false, zoomControl: true });
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap contributors",
      }).addTo(state.map);
    }
    [state.routeLayer, state.originMarker, state.destinationMarker, state.movingMarker, ...state.milestoneMarkers]
      .forEach((l) => { if (l) state.map.removeLayer(l); });
    state.milestoneMarkers = [];

    state.routeLayer = L.polyline([origin, dest], { color: "#91e7bf", weight: 3, dashArray: "8 8", className: "tracking-route-line" }).addTo(state.map);
    state.originMarker = L.marker(origin, {
      icon: L.divIcon({ className: "tracking-marker-origin", html: '<span class="map-pin"></span>', iconSize: [20, 20], iconAnchor: [10, 10] }),
    }).addTo(state.map).bindPopup(`${esc(data.origin_name || "Origin")} (Pickup)`);
    state.destinationMarker = L.marker(dest, {
      icon: L.divIcon({ className: "tracking-marker-destination", html: '<span class="map-pin destination-pin"></span>', iconSize: [20, 20], iconAnchor: [10, 10] }),
    }).addTo(state.map).bindPopup(`${esc(data.destination_name || "Destination")} (Arrived)`);

    const seq = data.milestone_sequence || MILESTONES;
    (data.milestones || []).forEach((m) => {
      const idx = Math.max(0, seq.indexOf(m.status));
      const frac = idx / Math.max(1, seq.length - 1);
      const lat = origin[0] + (dest[0] - origin[0]) * frac;
      const lng = origin[1] + (dest[1] - origin[1]) * frac;
      const pin = L.circleMarker([lat, lng], {
        radius: 4.5,
        color: "#061114",
        weight: 1.5,
        fillColor: "#a8f1d4",
        fillOpacity: 0.95,
      }).addTo(state.map).bindTooltip(`${m.status}: ${m.location}`, { direction: "top" });
      state.milestoneMarkers.push(pin);
    });

    const targetRatio = Number(data.progress_ratio ?? 0);
    const currentPoint = [
      origin[0] + (dest[0] - origin[0]) * targetRatio,
      origin[1] + (dest[1] - origin[1]) * targetRatio,
    ];
    state.movingMarker = L.circleMarker(origin, {
      radius: 7,
      color: "#d9ffe9",
      weight: 2,
      fillColor: "#68dda8",
      fillOpacity: 1,
      className: "tracking-moving-pulse",
    }).addTo(state.map).bindTooltip(`${data.status} (${Math.round(targetRatio * 100)}%)`);

    state.map.fitBounds(state.routeLayer.getBounds(), { padding: [36, 36], maxZoom: 4 });
    requestAnimationFrame(() => state.map.invalidateSize());
    setTimeout(() => { if (state.map) state.map.invalidateSize(); }, 200);

    if (state.animationFrame) cancelAnimationFrame(state.animationFrame);
    const start = performance.now();
    const duration = 1800;
    const animate = (now) => {
      if (!state.movingMarker) return;
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      state.movingMarker.setLatLng([
        origin[0] + (currentPoint[0] - origin[0]) * eased,
        origin[1] + (currentPoint[1] - origin[1]) * eased,
      ]);
      if (t < 1) state.animationFrame = requestAnimationFrame(animate);
    };
    state.animationFrame = requestAnimationFrame(animate);
  }

  async function loadTracking(destination, shipmentId) {
    $("trackingError").hidden = true;
    try {
      const data = await api(`/api/tracking?${new URLSearchParams({ destination, shipment_id: shipmentId })}`, { roleOverride: "exporter" });
      drawTrackingMap(data);
    } catch (err) {
      $("trackingError").textContent = err.message;
      $("trackingError").hidden = false;
    }
  }

  function renderQuotes(quotes, history = []) {
    $("quoteCountChip").textContent = `${quotes.length} quote${quotes.length === 1 ? "" : "s"}`;
    const grid = $("quotesComparisonGrid");
    if (!grid) return;
    if (!quotes.length) {
      grid.innerHTML = '<span class="muted-note">No quotes received yet.</span>';
      return;
    }
    const selectableQuotes = quotes.filter((q) => q.validity_status !== "expired");
    const tagPool = selectableQuotes.length ? selectableQuotes : quotes;
    const minPrice = Math.min(...tagPool.map((q) => Number(q.price)));
    const minTransit = Math.min(...tagPool.map((q) => Number(q.transit_days)));
    const maxRating = Math.max(...tagPool.map((q) => Number(q.provider_rating || 0)));

    grid.innerHTML = quotes.map((q) => {
      const tags = [];
      if (q.validity_status !== "expired" || !selectableQuotes.length) {
        if (Number(q.price) === minPrice) tags.push('<span class="quote-tag cheapest">Cheapest</span>');
        if (Number(q.transit_days) === minTransit) tags.push('<span class="quote-tag fastest">Fastest</span>');
        if (Number(q.provider_rating || 0) === maxRating) tags.push('<span class="quote-tag top-rated">Top rated</span>');
        if (Array.isArray(q.tags) && q.tags.includes("Best value")) tags.push('<span class="quote-tag best-value">Best value</span>');
      }

      const vStatus = q.validity_status || "valid";
      const hrsLeft = Number(q.hours_remaining ?? 0);
      const vBadgeCls = vStatus === "expired" ? "alert" : vStatus === "expiring_soon" ? "warn" : "ok";
      const vText = vStatus === "expired"
        ? `Expired (${fmt(Math.abs(hrsLeft), 0)}h ago)`
        : vStatus === "expiring_soon"
          ? `Expiring soon · ${fmt(hrsLeft, 0)}h left`
          : `Valid · ${fmt(hrsLeft / 24, 1)}d left`;

      const diffLine = q.price_diff_vs_best_value !== undefined
        ? `<span class="muted-note">vs Best value: ${q.price_diff_vs_best_value >= 0 ? "+" : ""}${esc(q.currency)} ${fmt(q.price_diff_vs_best_value, 0)} · ${q.days_diff_vs_best_value >= 0 ? "+" : ""}${q.days_diff_vs_best_value}d</span>`
        : "";
      const rateDelta = q.price_diff_amount != null
        ? `<span class="meta-chip warn">v${q.version} · ${q.price_diff_amount >= 0 ? "+" : ""}${esc(q.currency)} ${fmt(q.price_diff_amount, 0)} (${q.price_diff_percent >= 0 ? "+" : ""}${fmt(q.price_diff_percent, 1)}%)</span>`
        : "";
      const isDisabled = q.selected || vStatus === "expired";
      const selectLabel = q.selected ? "Awarded ✓" : (vStatus === "expired" ? "Expired · Cannot Select" : "Select");

      return `
      <div class="quote-card ${q.selected ? "selected" : ""}">
        <div class="card-top">
          <div>
            <strong>${esc(q.provider_name)} ${q.version > 1 ? `(v${q.version})` : ""}</strong>
            <div class="muted-note">★ ${fmt(q.provider_rating, 1)} · Expires ${esc(q.expires_at_ist || `${q.validity_days}d`)}</div>
          </div>
          <span class="meta-chip ${vBadgeCls}">${esc(vText)}</span>
        </div>
        ${tags.length ? `<div class="quote-tags">${tags.join("")}</div>` : ""}
        ${rateDelta}
        <div class="quote-price">${esc(q.currency)} ${fmt(q.price, 0)} <small style="font-size:12px;color:#93aba3">(${q.transit_days}d)</small></div>
        ${diffLine}
        ${vStatus === "expired" ? '<span class="muted-note" style="color:#ff9b91">Selection blocked: quote validity window has expired.</span>' : ""}
        ${q.pending_exporter_approval ? '<span class="muted-note" style="color:#ffe0b8">Previously awarded rate changed — review &amp; re-select to approve.</span>' : ""}
        <span class="muted-note">${esc(q.notes || "Standard port-to-port service")}</span>
        <button type="button" class="${q.selected ? "quiet-button" : "analyze-button"} select-quote-btn" data-qid="${esc(q.id)}" ${isDisabled ? "disabled" : ""}>
          ${esc(selectLabel)}
        </button>
        <div class="rate-change-inline">
          <input type="number" step="0.01" min="1" placeholder="New price" id="rateInput-${esc(q.id)}">
          <button type="button" class="quiet-button rate-change-btn" data-qid="${esc(q.id)}">Rate changed</button>
        </div>
      </div>`;
    }).join("");

    const histToggle = $("quoteHistoryToggle");
    const histList = $("quoteHistoryList");
    if (histToggle && histList) {
      histToggle.hidden = !history.length;
      if ($("quoteHistoryCount")) $("quoteHistoryCount").textContent = String(history.length);
      histList.innerHTML = history.map((h) => `
        <div class="list-card">
          <div class="list-card-top">
            <strong>${esc(h.provider_name)} · v${h.version} (Archived)</strong>
            <span class="meta-chip">${esc(h.currency)} ${fmt(h.price, 0)}</span>
          </div>
          <span class="muted-note">${esc(h.notes || "")} · Created ${esc(formatIST(h.created_at))}</span>
        </div>`).join("");
    }

    grid.querySelectorAll(".select-quote-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/quotes/${btn.dataset.qid}/select`, { method: "POST", roleOverride: "exporter" });
        recordTrace("span.quote_select", 9, 0, 0, null, "quote awarded");
        await loadShipments(state.activeShipmentId);
      });
    });

    grid.querySelectorAll(".rate-change-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const qid = btn.dataset.qid;
        const val = Number($(`rateInput-${qid}`)?.value);
        if (!val || val <= 0) return;
        await api(`/api/quotes/${encodeURIComponent(qid)}/rate-change`, {
          method: "POST",
          roleOverride: "exporter",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ new_price: val }),
        });
        await loadWorkspace(state.activeShipmentId);
        await loadAllAlertsSummary();
      });
    });
  }

  function renderTasks(tasks) {
    $("taskCountChip").textContent = `${tasks.length} task${tasks.length === 1 ? "" : "s"}`;
    // Exporter assigns and monitors tasks; partner-only status actions live in Partner View.
    $("taskBoardList").innerHTML = tasks.map((t) => `
      <div class="list-card">
        <div class="list-card-top">
          <strong>${esc(t.title)}</strong>
          <span class="meta-chip ${t.status === "completed" ? "ok" : t.status === "assigned" ? "warn" : ""}">${esc(t.status.replace("_", " "))}</span>
        </div>
        <span class="muted-note">Owner: ${esc(t.provider_name)} · Due: ${esc(t.due_at)}</span>
      </div>`).join("") || '<span class="muted-note">No tasks assigned yet.</span>';
  }

  function renderDocuments(docs) {
    $("docCountChip").textContent = `${docs.length} doc${docs.length === 1 ? "" : "s"}`;
    $("documentVaultList").innerHTML = docs.map((d) => {
      const nextAccess = d.access_level === "exporter_only" ? "shared_with_assigned_partners" : "exporter_only";
      const nextLabel = d.access_level === "exporter_only" ? "Share with Assigned Stakeholders" : "Make Exporter Only";
      const accessText = d.access_level === "shared_with_assigned_partners" ? "shared with assigned stakeholders" : d.access_level.replace(/_/g, " ");
      const roleText = d.uploaded_by_role === "partner" ? "stakeholder" : d.uploaded_by_role;
      return `
      <div class="list-card">
        <div class="list-card-top">
          <strong>${esc(d.filename)}</strong>
          <span class="meta-chip ok">v${d.version} · ${esc(d.doc_type.replace("_", " "))}</span>
        </div>
        <span class="muted-note">Access: ${esc(accessText)} · By ${esc(roleText)}</span>
        ${d.content_summary ? `<span class="muted-note">${esc(d.content_summary)}</span>` : ""}
        <div class="list-card-actions">
          <button type="button" class="toggle-doc-access" data-docid="${esc(d.id)}" data-access="${esc(nextAccess)}">${nextLabel}</button>
        </div>
          <details class="audit-details">
          <summary>Audit trail (${(d.audit_trail || []).length} event)</summary>
          <ul>${(d.audit_trail || []).map((a) => `<li>v${a.version} ${esc(a.action)} (${esc(a.doc_type || d.doc_type)}) by ${esc(a.by)} at ${esc(formatIST(a.at))}</li>`).join("")}</ul>
        </details>
      </div>`;
    }).join("") || '<span class="muted-note">No documents shared yet.</span>';

    $("documentVaultList").querySelectorAll(".toggle-doc-access").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/documents/${btn.dataset.docid}/access`, {
          method: "PATCH",
          roleOverride: "exporter",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ access_level: btn.dataset.access }),
        });
        await loadWorkspace(state.activeShipmentId);
      });
    });
  }

  function renderMessages(messages, targetId = "messageThreadList", chipId = "msgCountChip") {
    if ($(chipId)) $(chipId).textContent = `${messages.length} msg${messages.length === 1 ? "" : "s"}`;
    const thread = $(targetId);
    if (!thread) return;
    thread.innerHTML = messages.map((m) => `
      <div class="msg-bubble ${m.is_query ? "query" : ""}">
        <div class="msg-meta">
          <strong>${esc(m.sender_name)} (${esc(m.sender_role)}${m.is_query ? " · QUERY" : ""})</strong>
          <span>${esc(formatIST(m.created_at))}</span>
        </div>
        <div>${esc(m.body)}</div>
      </div>`).join("") || '<span class="muted-note">No messages yet.</span>';
    thread.scrollTop = thread.scrollHeight;
  }

  function renderAuditLogs(logs, listId, chipId) {
    if ($(chipId)) $(chipId).textContent = `${logs.length} event${logs.length === 1 ? "" : "s"}`;
    const el = $(listId);
    if (!el) return;
    el.innerHTML = logs.map((a) => `
      <div class="list-card">
        <div class="list-card-top">
          <strong>${esc(a.actor_name)} · ${esc(a.action.replace(/_/g, " "))}</strong>
          <span class="meta-chip">${esc(formatIST(a.at))}</span>
        </div>
        <span class="muted-note">${esc(a.detail)}</span>
      </div>`).join("") || '<span class="muted-note">No stakeholder audit events yet.</span>';
  }

  function renderShipmentAlerts(notifs) {
    $("shipmentAlertsList").innerHTML = notifs.map((n) => `
      <div class="list-card">
        <div class="list-card-top">
          <strong>${esc(n.title)}</strong>
          <span class="meta-chip ${n.acknowledged ? "ok" : n.severity === "critical" ? "alert" : "warn"}">${n.acknowledged ? "Acknowledged" : esc(n.trigger_type.replace("_", " "))}</span>
        </div>
        <span class="muted-note">${esc(n.message)}</span>
        ${!n.acknowledged ? `<div class="list-card-actions"><button type="button" class="ack-notif-btn" data-nid="${esc(n.id)}">Acknowledge Alert</button></div>` : ""}
      </div>`).join("") || '<span class="muted-note">No alerts on this shipment.</span>';

    $("shipmentAlertsList").querySelectorAll(".ack-notif-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/notifications/${btn.dataset.nid}/ack`, { method: "PATCH", roleOverride: "exporter" });
        await loadWorkspace(state.activeShipmentId);
        await loadAllAlertsSummary();
      });
    });
  }

  async function assignTaskToShipment(providerId, title) {
    if (!state.activeShipmentId) return;
    await api("/api/tasks", {
      method: "POST",
      roleOverride: "exporter",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ shipment_id: state.activeShipmentId, provider_id: providerId, title, owner_role: "partner" }),
    });
    await loadWorkspace(state.activeShipmentId);
    $("workspace-tasks").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function loadPartnerPortal() {
    const pid = $("partnerIdentitySelect")?.value || state.partnerId;
    state.partnerId = pid;
    if (!pid) return;

    const shipRes = await api("/api/shipments", { roleOverride: "partner", providerOverride: pid });
    const assignedShips = shipRes.shipments || [];
    $("partnerShipmentCount").textContent = `${assignedShips.length} shipment${assignedShips.length === 1 ? "" : "s"}`;

    if (!assignedShips.some((s) => s.id === state.partnerShipmentId)) {
      state.partnerShipmentId = assignedShips[0]?.id || null;
    }

    const activeShip = assignedShips.find((s) => s.id === state.partnerShipmentId);
    if ($("partnerBanner")) {
      const ref = activeShip ? activeShip.reference_code : "none assigned";
      const bannerTitle = `${trRoot("banner_prefix", "Stakeholder view of shipment")} ${ref} ${trRoot("banner_suffix", "(simulated)")}`;
      const bannerSub = trRoot("banner_desc", "Scoped to your assigned shipments, tasks, milestones, queries, and shared documents.");
      $("partnerBanner").innerHTML = `
        <strong>${esc(bannerTitle)}</strong>
        <span>${esc(bannerSub)}</span>`;
    }

    const shipOpts = assignedShips.map((s) => `<option value="${esc(s.id)}">${esc(s.reference_code)} (${esc(s.origin_port)} → ${esc(s.destination_port)})</option>`).join("");
    ["partnerShipmentSelect", "partnerDocShipmentSelect", "partnerQuoteShipmentSelect"].forEach((id) => {
      if ($(id)) {
        $(id).innerHTML = shipOpts || '<option value="">No assigned shipments</option>';
        if (state.partnerShipmentId) $(id).value = state.partnerShipmentId;
      }
    });

    $("partnerShipmentsList").innerHTML = assignedShips.map((s) => `
      <button type="button" class="shipment-item ${s.id === state.partnerShipmentId ? "active" : ""}" data-psid="${esc(s.id)}">
        <span class="shipment-item-top">
          <span>${esc(s.reference_code)} · ${esc(s.origin_port)} → ${esc(s.destination_port)}</span>
          <span class="meta-chip ok">${esc(trNested("milestones", s.status, s.status))}</span>
        </span>
        <small>${esc(s.exporter_name)} · ${esc(s.cargo_type)} · ${esc(s.container_count)}</small>
      </button>`).join("") || `<span class="muted-note">${esc(trRoot("no_shipments", "No shipments assigned to this stakeholder yet."))}</span>`;

    $("partnerShipmentsList").querySelectorAll("[data-psid]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.partnerShipmentId = btn.dataset.psid;
        await loadPartnerPortal();
      });
    });

    const taskData = await api("/api/tasks", { roleOverride: "partner", providerOverride: pid });
    const tasks = taskData.tasks || [];
    $("partnerTaskCount").textContent = `${tasks.length} task${tasks.length === 1 ? "" : "s"}`;
    const btnAck = trRoot("btn_acknowledge", "Acknowledge");
    const btnProg = trRoot("btn_in_progress", "In Progress");
    const btnComp = trRoot("btn_complete", "Complete");
    const lblDue = trRoot("label_due", "Due");
    $("partnerTasksList").innerHTML = tasks.map((t) => `
      <div class="list-card">
        <div class="list-card-top">
          <strong>${esc(t.shipment_ref)} · ${esc(t.title)}</strong>
          <span class="meta-chip">${esc(trNested("statuses", t.status, t.status.replace("_", " ")))}</span>
        </div>
        <span class="muted-note">${esc(lblDue)}: ${esc(t.due_at)}</span>
        <div class="list-card-actions">
          <button type="button" data-ptid="${esc(t.id)}" data-pst="acknowledged">${esc(btnAck)}</button>
          <button type="button" data-ptid="${esc(t.id)}" data-pst="in_progress">${esc(btnProg)}</button>
          <button type="button" data-ptid="${esc(t.id)}" data-pst="completed">${esc(btnComp)}</button>
        </div>
      </div>`).join("") || `<span class="muted-note">${esc(trRoot("no_tasks_assigned", "No tasks assigned to this stakeholder yet."))}</span>`;

    $("partnerTasksList").querySelectorAll("button[data-ptid]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/tasks/${btn.dataset.ptid}`, {
          method: "PATCH",
          roleOverride: "partner",
          providerOverride: pid,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: btn.dataset.pst }),
        });
        await loadPartnerPortal();
      });
    });

    if (state.partnerShipmentId) {
      const ws = await api(`/api/shipments/${encodeURIComponent(state.partnerShipmentId)}`, {
        roleOverride: "partner",
        providerOverride: pid,
      });
      renderMessages(ws.messages || [], "partnerMessagesList", "partnerMsgCount");
      const docs = ws.documents || [];
      $("partnerSharedDocCount").textContent = `${docs.length} shared`;
      $("partnerSharedDocsList").innerHTML = docs.map((d) => `
        <div class="list-card">
          <div class="list-card-top">
            <strong>${esc(d.filename)}</strong>
            <span class="meta-chip ok">v${d.version} · ${esc(d.doc_type.replace("_", " "))}</span>
          </div>
          <span class="muted-note">Shared with stakeholders · By ${esc(d.uploaded_by_role === "partner" ? "stakeholder" : d.uploaded_by_role)}</span>
          <details class="audit-details">
            <summary>Audit trail (${(d.audit_trail || []).length} event)</summary>
            <ul>${(d.audit_trail || []).map((a) => `<li>v${a.version} ${esc(a.action)} (${esc(a.doc_type || d.doc_type)}) by ${esc(a.by)} at ${esc(formatIST(a.at))}</li>`).join("")}</ul>
          </details>
        </div>`).join("") || '<span class="muted-note">No shared documents yet.</span>';
      renderAuditLogs(ws.audit_logs || [], "partnerAuditList", "partnerAuditCount");
      const ownQuotes = ws.quotes || [];
      if ($("partnerOwnQuoteCount")) $("partnerOwnQuoteCount").textContent = `${ownQuotes.length} submitted`;
      if ($("partnerOwnQuotesList")) {
        $("partnerOwnQuotesList").innerHTML = ownQuotes.map((q) => `
          <div class="list-card">
            <div class="list-card-top">
              <strong>${esc(q.currency)} ${fmt(q.price, 0)} · ${q.transit_days}d transit (v${q.version || 1})</strong>
              <span class="meta-chip ${q.selected ? "ok" : q.validity_status === "expired" ? "alert" : ""}">${q.selected ? "Awarded ✓" : esc((q.validity_status || "valid").replace("_", " "))}</span>
            </div>
            <span class="muted-note">${esc(q.notes || "Quote submitted")}</span>
            <div class="rate-change-inline">
              <input type="number" step="0.01" min="1" placeholder="New price" id="partnerRateInput-${esc(q.id)}">
              <button type="button" class="quiet-button partner-rate-btn" data-qid="${esc(q.id)}">Rate changed</button>
            </div>
          </div>`).join("") || '<span class="muted-note">No quotes submitted by this stakeholder yet.</span>';

        $("partnerOwnQuotesList").querySelectorAll(".partner-rate-btn").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const qid = btn.dataset.qid;
            const newPrice = Number($(`partnerRateInput-${qid}`)?.value);
            if (!newPrice || newPrice <= 0) return;
            await api(`/api/quotes/${encodeURIComponent(qid)}/rate-change`, {
              method: "POST",
              roleOverride: "partner",
              providerOverride: pid,
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ new_price: newPrice }),
            });
            await loadPartnerPortal();
          });
        });
      }
    } else {
      renderMessages([], "partnerMessagesList", "partnerMsgCount");
      $("partnerSharedDocCount").textContent = "0 shared";
      $("partnerSharedDocsList").innerHTML = '<span class="muted-note">Select an assigned shipment to view shared documents.</span>';
      renderAuditLogs([], "partnerAuditList", "partnerAuditCount");
      if ($("partnerOwnQuoteCount")) $("partnerOwnQuoteCount").textContent = "0 submitted";
      if ($("partnerOwnQuotesList")) $("partnerOwnQuotesList").innerHTML = "";
    }
  }

  async function loadIntegrations() {
    const data = await api("/api/integrations", { roleOverride: "exporter" });
    state.integrations = data.integrations || [];
    $("integrationCardsGrid").innerHTML = state.integrations.map((i) => `
      <article class="integration-card">
        <div class="card-top">
          <div>
            <h3>${esc(i.provider_name)}</h3>
            <span class="muted-note">${esc(i.category.replace("_", " "))} · Mode: <b>${esc(i.integration_mode.replace("_", " ").toUpperCase())}</b></span>
          </div>
          <span class="meta-chip ${i.status === "connected" || i.status === "active" ? "ok" : "warn"}">${esc(i.status)}</span>
        </div>
        <span class="muted-note">Last sync: ${esc(i.last_sync_at ? formatIST(i.last_sync_at) : "Never")}</span>
        <a class="quiet-button" href="/stakeholder/${esc(i.magic_token)}" target="_blank" rel="noopener">Open Magic Link (/stakeholder/${esc(i.magic_token)})</a>
      </article>`).join("");
  }

  // --- Form Event Listeners ---

  $("shipmentRfqForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errBox = $("rfqError");
    errBox.hidden = true;
    const btn = $("createMatchBtn");
    btn.disabled = true;
    $("createMatchText").textContent = "Creating & Matching…";
    try {
      const fd = Object.fromEntries(new FormData(e.target).entries());
      const shipRes = await api("/api/shipments", {
        method: "POST",
        roleOverride: "exporter",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          exporter_name: fd.exporter_name,
          origin_port: fd.origin_port,
          destination_port: fd.destination_port,
          cargo_type: fd.cargo_type,
          container_count: fd.container_count,
        }),
      });
      const shipment = shipRes.shipment;
      const rfqRes = await api("/api/service-requests", {
        method: "POST",
        roleOverride: "exporter",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          shipment_id: shipment.id,
          category: fd.category,
          origin_port: fd.origin_port,
          destination_port: fd.destination_port,
          cargo_type: fd.cargo_type,
          notes: fd.notes || "",
        }),
      });
      await loadShipments(shipment.id);

      const chaosQuery = $("chaosToggle")?.checked ? "?chaos=true" : "";
      const matchRes = await api(`/api/match${chaosQuery}`, {
        method: "POST",
        roleOverride: "exporter",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          shipment_id: shipment.id,
          service_request_id: rfqRes.service_request.id,
          category: fd.category,
          origin_port: fd.origin_port,
          destination_port: fd.destination_port,
          cargo_type: fd.cargo_type,
          notes: fd.notes || "",
        }),
      });

      const tok = (matchRes.tokens?.input || 0) + (matchRes.tokens?.output || 0);
      recordTrace("span.smart_match", matchRes.latency_ms, tok, matchRes.cost_usd, matchRes.trace_id, `${matchRes.matches.length} ranked`);
      renderMatchCards(matchRes.matches || [], `${matchRes.model} · ${fmt(matchRes.latency_ms)} ms · ${tok} tokens`);
      $("matchResultsSection").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      errBox.textContent = err.message;
      errBox.hidden = false;
    } finally {
      btn.disabled = false;
      $("createMatchText").textContent = "Create Shipment & Match AI";
    }
  });

  ["filterCategory", "filterLane", "filterCargo"].forEach((id) => {
    $(id)?.addEventListener("input", () => loadProviders());
    $(id)?.addEventListener("change", () => loadProviders());
  });

  $("assignTaskForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeShipmentId) return;
    const fd = Object.fromEntries(new FormData(e.target).entries());
    await api("/api/tasks", {
      method: "POST",
      roleOverride: "exporter",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ shipment_id: state.activeShipmentId, provider_id: fd.provider_id, title: fd.title, due_at: fd.due_at }),
    });
    e.target.reset();
    await loadWorkspace(state.activeShipmentId);
  });

  $("uploadDocForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeShipmentId) return;
    const fd = new FormData(e.target);
    fd.append("shipment_id", state.activeShipmentId);
    fd.append("uploaded_by_role", "exporter");
    fd.append("uploaded_by_name", state.workspace?.shipment?.exporter_name || "Exporter");
    const file = $("vaultFileInput")?.files?.[0];
    if (!fd.get("filename") && file) fd.set("filename", file.name);
    if (!fd.get("filename")) fd.set("filename", `${fd.get("doc_type")}_${Date.now()}.pdf`);
    const res = await api("/api/documents", { method: "POST", roleOverride: "exporter", body: fd });
    recordTrace("span.document_share", 8, 0, 0, res.trace_id, `v${res.document.version}`);
    e.target.reset();
    await loadWorkspace(state.activeShipmentId);
  });

  $("partnerDocForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const pid = $("partnerIdentitySelect")?.value || state.partnerId;
    const pname = $("partnerIdentitySelect")?.selectedOptions[0]?.textContent || "Partner";
    const fd = new FormData(e.target);
    fd.append("uploaded_by_role", "partner");
    fd.append("uploaded_by_name", pname);
    fd.append("access_level", "shared_with_assigned_partners");
    const file = $("partnerDocFileInput")?.files?.[0];
    if (!fd.get("filename") && file) fd.set("filename", file.name);
    if (!fd.get("filename")) fd.set("filename", `partner_${fd.get("doc_type")}_${Date.now()}.pdf`);
    const res = await api("/api/documents", { method: "POST", roleOverride: "partner", providerOverride: pid, body: fd });
    $("partnerDocResult").textContent = `Uploaded ${res.document.filename} (v${res.document.version}) to shared vault.`;
    recordTrace("span.document_share", 9, 0, 0, res.trace_id, `partner v${res.document.version}`);
    e.target.reset();
    await loadPartnerPortal();
  });

  $("partnerQuoteForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const pid = $("partnerIdentitySelect")?.value || state.partnerId;
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const res = await api("/api/quotes", {
      method: "POST",
      roleOverride: "partner",
      providerOverride: pid,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        shipment_id: fd.shipment_id,
        provider_id: pid,
        price: Number(fd.price),
        currency: fd.currency,
        transit_days: Number(fd.transit_days),
        validity_days: Number(fd.validity_days),
        notes: fd.notes || "",
      }),
    });
    $("partnerQuoteResult").textContent = `Submitted quote: ${res.quote.currency} ${fmt(res.quote.price, 0)} (${res.quote.transit_days}d).`;
    e.target.reset();
    await loadPartnerPortal();
  });

  $("postMessageForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeShipmentId) return;
    const fd = new FormData(e.target);
    await api("/api/messages", {
      method: "POST",
      roleOverride: "exporter",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        shipment_id: state.activeShipmentId,
        sender_role: "exporter",
        sender_name: state.workspace?.shipment?.exporter_name || "Exporter",
        body: fd.get("body"),
        is_query: false,
      }),
    });
    e.target.reset();
    await loadWorkspace(state.activeShipmentId);
  });

  $("partnerMessageForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.partnerShipmentId) return;
    const pid = $("partnerIdentitySelect")?.value || state.partnerId;
    const pname = $("partnerIdentitySelect")?.selectedOptions[0]?.textContent || "Partner";
    const fd = new FormData(e.target);
    await api("/api/messages", {
      method: "POST",
      roleOverride: "partner",
      providerOverride: pid,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        shipment_id: state.partnerShipmentId,
        sender_role: "partner",
        sender_name: pname,
        body: fd.get("body"),
        is_query: Boolean(fd.get("is_query")),
      }),
    });
    e.target.reset();
    await loadPartnerPortal();
  });

  $("runExceptionCheckBtn")?.addEventListener("click", async () => {
    if (!state.activeShipmentId) return;
    const res = await api(`/api/shipments/${state.activeShipmentId}/check-exceptions`, { method: "POST", roleOverride: "exporter" });
    recordTrace("span.notification_trigger", 10, 0, 0, res.trace_id, `${res.created.length} new alert(s)`);
    await loadWorkspace(state.activeShipmentId);
    await loadAllAlertsSummary();
  });

  $("simulateAlertForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeShipmentId) return;
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const disruptionTypes = new Set(["vessel_delay", "port_congestion", "customs_hold", "route_disruption", "container_shortage"]);
    if (disruptionTypes.has(fd.trigger_type)) {
      const res = await api(`/api/shipments/${encodeURIComponent(state.activeShipmentId)}/disruption-playbook`, {
        method: "POST",
        roleOverride: "exporter",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          alert_type: fd.trigger_type,
          delay_hours: Number(fd.delay_hours ?? 24),
          message: fd.message,
        }),
      });
      recordTrace("span.disruption_playbook", res.latency_ms, 0, 0, res.trace_id, fd.trigger_type);
    } else {
      const titles = { cutoff_missed: "Cut-off Missed", rate_change: "Freight Rate Revised" };
      const res = await api("/api/notifications", {
        method: "POST",
        roleOverride: "exporter",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          shipment_id: state.activeShipmentId,
          trigger_type: fd.trigger_type,
          severity: fd.trigger_type === "rate_change" ? "warning" : "critical",
          title: titles[fd.trigger_type] || "Exception Alert",
          message: fd.message,
        }),
      });
      recordTrace("span.notification_trigger", res.latency_ms, 0, 0, res.trace_id, fd.trigger_type);
    }
    e.target.reset();
    await loadWorkspace(state.activeShipmentId);
    await loadAllAlertsSummary();
  });

  $("createPlanTasksBtn")?.addEventListener("click", async () => {
    if (!state.activeShipmentId) return;
    await api(`/api/shipments/${encodeURIComponent(state.activeShipmentId)}/reverse-plan/create-tasks`, {
      method: "POST",
      roleOverride: "exporter",
    });
    await loadWorkspace(state.activeShipmentId);
  });

  $("recalcPlanBtn")?.addEventListener("click", async () => {
    if (!state.activeShipmentId) return;
    await api(`/api/shipments/${encodeURIComponent(state.activeShipmentId)}/reverse-plan/recalculate`, {
      method: "POST",
      roleOverride: "exporter",
    });
    await loadWorkspace(state.activeShipmentId);
  });

  $("detentionSettingsForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeShipmentId) return;
    const raw = Object.fromEntries(new FormData(e.target).entries());
    const payload = {
      origin_free_days: Number(raw.origin_free_days),
      destination_free_days: Number(raw.destination_free_days),
      origin_daily_charge_estimate: raw.origin_daily_charge_estimate !== "" ? Number(raw.origin_daily_charge_estimate) : null,
      destination_daily_charge_estimate: raw.destination_daily_charge_estimate !== "" ? Number(raw.destination_daily_charge_estimate) : null,
    };
    await api(`/api/shipments/${encodeURIComponent(state.activeShipmentId)}/detention-settings`, {
      method: "PATCH",
      roleOverride: "exporter",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    await loadWorkspace(state.activeShipmentId);
    await loadAllAlertsSummary();
  });

  $("partnerIdentitySelect")?.addEventListener("change", async () => {
    state.partnerId = $("partnerIdentitySelect").value;
    state.partnerShipmentId = null;
    await loadPartnerPortal();
  });

  $("partnerMilestoneForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const pid = $("partnerIdentitySelect").value;
    const pname = $("partnerIdentitySelect").selectedOptions[0]?.textContent || "Partner";
    const sid = fd.get("shipment_id");
    const res = await api("/api/milestones", {
      method: "POST",
      roleOverride: "partner",
      providerOverride: pid,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ shipment_id: sid, provider_id: pid, status: fd.get("status"), location: fd.get("location"), note: fd.get("note"), source: "portal" }),
    });
    if (fd.get("raise_query")) {
      await api("/api/messages", {
        method: "POST",
        roleOverride: "partner",
        providerOverride: pid,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ shipment_id: sid, sender_role: "partner", sender_name: pname, body: fd.get("note"), is_query: true }),
      });
    }
    recordTrace("span.milestone_update", res.latency_ms, 0, 0, res.trace_id, String(fd.get("status")));
    e.target.reset();
    await loadShipments(state.activeShipmentId);
    await loadPartnerPortal();
    await loadIntegrations();
  });

  $("apiPushForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const res = await api("/api/provider/update", {
      method: "POST",
      roleOverride: "exporter",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fd),
    });
    $("apiPushResult").textContent = `API Push succeeded (${fmt(res.latency_ms)} ms) · Milestone ${res.milestone.status}.`;
    recordTrace("span.provider_import", res.latency_ms, 0, 0, res.trace_id, `api_push:${res.milestone.status}`);
    await loadShipments(fd.shipment_id);
    await loadIntegrations();
  });

  $("csvImportForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await api("/api/provider/import", { method: "POST", roleOverride: "exporter", body: new FormData(e.target) });
    $("csvImportResult").textContent = `Imported ${res.imported_count} milestone(s) (${fmt(res.latency_ms)} ms).`;
    recordTrace("span.provider_import", res.latency_ms, 0, 0, res.trace_id, `${res.imported_count} rows`);
    e.target.reset();
    await loadShipments(state.activeShipmentId);
    await loadIntegrations();
  });

  document.querySelectorAll(".role-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.role = btn.dataset.role;
      applyRoleVisibility();
      if (state.role === "partner") {
        await loadPartnerPortal();
      } else if (state.activeShipmentId) {
        await loadWorkspace(state.activeShipmentId);
      }
    });
  });

  const menuBtn = $("menuToggle"), nav = $("primaryNav");
  menuBtn?.addEventListener("click", () => {
    const open = nav.classList.toggle("open");
    menuBtn.setAttribute("aria-expanded", String(open));
  });
  nav?.querySelectorAll("a").forEach((a) => a.addEventListener("click", () => nav.classList.remove("open")));

  $("copyTrackingLinkBtn")?.addEventListener("click", async () => {
    const url = $("copyTrackingLinkBtn")?.dataset.trackUrl;
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      // Clipboard API may require secure context; keep fallback label update
    }
    $("copyTrackingLinkBtn").textContent = "Copied ✓";
    setTimeout(() => {
      if ($("copyTrackingLinkBtn")) $("copyTrackingLinkBtn").textContent = "🔗 Copy Tracking Link";
    }, 2000);
  });

  async function simulateAndEscalate(hours) {
    if (!state.activeShipmentId) return;
    await api(`/api/shipments/${encodeURIComponent(state.activeShipmentId)}/simulate-time`, {
      method: "POST",
      roleOverride: "exporter",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hours }),
    });
    const escRes = await api(`/api/shipments/${encodeURIComponent(state.activeShipmentId)}/escalate`, {
      method: "POST",
      roleOverride: "exporter",
    });
    recordTrace("span.auto_escalation", escRes.latency_ms, 0, 0, escRes.trace_id, `+${hours}h`);
    await loadWorkspace(state.activeShipmentId);
    await loadAllAlertsSummary();
  }

  $("simTime6Btn")?.addEventListener("click", () => simulateAndEscalate(6));
  $("simTime12Btn")?.addEventListener("click", () => simulateAndEscalate(12));
  $("escalateNowBtn")?.addEventListener("click", async () => {
    if (!state.activeShipmentId) return;
    const escRes = await api(`/api/shipments/${encodeURIComponent(state.activeShipmentId)}/escalate`, {
      method: "POST",
      roleOverride: "exporter",
    });
    recordTrace("span.auto_escalation", escRes.latency_ms, 0, 0, escRes.trace_id, "manual");
    await loadWorkspace(state.activeShipmentId);
    await loadAllAlertsSummary();
  });

  $("assistantChips")?.querySelectorAll(".prompt-chip").forEach((chip) => {
    chip.addEventListener("click", () => askAssistant(chip.dataset.q || chip.textContent));
  });
  $("assistantChatForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("assistantChatInput");
    const msg = input?.value?.trim();
    if (!msg) return;
    input.value = "";
    await askAssistant(msg);
  });
  $("runDocCheckBtn")?.addEventListener("click", async () => {
    if (!state.activeShipmentId) return;
    await loadDocumentCheck(state.activeShipmentId);
  });

  $("exportSummaryBtn")?.addEventListener("click", async () => {
    await triggerSummaryExport("pdf");
  });
  $("exportCsvBtn")?.addEventListener("click", async () => {
    await triggerSummaryExport("csv");
  });

  $("partnerLangToggle")?.querySelectorAll(".lang-switch-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.partnerLang = btn.dataset.lang === "hi" ? "hi" : "en";
      applyPartnerTranslations();
      await loadPartnerPortal();
    });
  });

  function initWorkspace() {
    initFirstRunGuide();
    applyRoleVisibility();
    Promise.all([loadHealth(), loadRules(), loadI18n(), loadImpact(), loadProviders(), loadShipments(), loadIntegrations()]);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initWorkspace);
  } else {
    initWorkspace();
  }
})();
