const state = {
  config: null,
  posts: [],
  variants: [],
  slots: [],
  history: [],
  mockPosts: [],
  ingestMode: "markdown",
  editingVariantId: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text == null ? "" : String(text);
  return div.innerHTML;
}

let toastTimer = null;
function showToast(message, isError = false) {
  const el = $("toast");
  el.textContent = message;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 5000);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.message || data.detail || `HTTP ${res.status}`);
    err.status = res.status;
    err.payload = data;
    throw err;
  }
  return data;
}

function isoMinutesFromNow(minutes) {
  return new Date(Date.now() + minutes * 60_000).toISOString().replace(/\.\d{3}Z$/, "Z");
}

function renderAdapters() {
  const map = state.config?.platform_adapters || {};
  $("adapterMap").innerHTML = Object.entries(map)
    .map(
      ([platform, adapter]) => `
      <div class="adapter-pill">
        <span class="plat">${escapeHtml(platform)}</span>
        <span class="target">&rarr; ${escapeHtml(adapter)}</span>
      </div>`
    )
    .join("");
}

function renderStats() {
  $("statPosts").textContent = String(state.posts.length);
  $("statApproved").textContent = String(
    state.variants.filter((v) => v.status === "approved").length
  );
  const published = state.slots.filter((s) => s.status === "published").length;
  $("statSlots").textContent = `${state.slots.length} / ${published}`;
  $("statDeduped").textContent = String(
    state.history.filter((h) => h.outcome === "deduplicated").length
  );
}

function renderPostSelect() {
  const select = $("manualPostSelect");
  if (state.posts.length === 0) {
    select.innerHTML = `<option value="">Ingest a post first</option>`;
    return;
  }
  select.innerHTML = state.posts
    .map((p) => `<option value="${p.id}">#${p.id} · ${escapeHtml(p.title)}</option>`)
    .join("");
}

function renderPosts() {
  const container = $("postsList");
  if (state.posts.length === 0) {
    container.innerHTML = `<p class="muted">No posts stored yet. Ingest Markdown or a URL above, or run <code>python -m scripts.seed</code>.</p>`;
    return;
  }
  container.innerHTML = state.posts
    .map(
      (p) => `
      <div class="item-card">
        <div class="item-top">
          <div>
            <span class="badge badge-platform">${escapeHtml(p.source_type)}</span>
            <span class="item-title"> #${p.id} · ${escapeHtml(p.title)}</span>
          </div>
          <div class="actions">
            <button class="btn btn-sm btn-primary" onclick="generateVariants(${p.id})">
              Generate Variants (${escapeHtml((state.config?.default_platforms || ["telegram","x","linkedin"]).join(", "))})
            </button>
          </div>
        </div>
        ${p.source_url ? `<div class="muted">Source URL: <a href="${escapeHtml(p.source_url)}" target="_blank" rel="noopener">${escapeHtml(p.source_url)}</a></div>` : ""}
        <div class="item-body">${escapeHtml(p.content.slice(0, 320))}${p.content.length > 320 ? "…" : ""}</div>
      </div>`
    )
    .join("");
}

function renderVariants() {
  const filter = $("variantStatusFilter").value;
  const items = filter
    ? state.variants.filter((v) => v.status === filter)
    : state.variants;
  const container = $("variantsList");
  if (items.length === 0) {
    container.innerHTML = `<p class="muted">No variants matching this filter.</p>`;
    return;
  }
  container.innerHTML = items
    .map((v) => {
      const charCount = v.rendered_text.length;
      const limit = state.config?.constraint_profiles?.[v.platform]?.max_length || "?";
      const isPublished = v.status === "published";
      return `
      <div class="item-card">
        <div class="item-top">
          <div class="actions">
            <span class="badge badge-platform">${escapeHtml(v.platform)}</span>
            <span class="badge badge-${escapeHtml(v.status)}">${escapeHtml(v.status)}</span>
            <span class="muted">Variant #${v.id} · Post #${v.post_id} · ${charCount}/${limit} chars · ${v.hashtags.length} tag(s) · via ${escapeHtml(v.generator_provider)}</span>
          </div>
          <div class="actions">
            ${!isPublished ? `<button class="btn btn-sm btn-ghost" onclick="openEdit(${v.id})">Edit</button>` : ""}
            ${!isPublished ? `<button class="btn btn-sm btn-approve" onclick="reviewVariant(${v.id}, 'approve')">Approve</button>` : ""}
            ${!isPublished ? `<button class="btn btn-sm btn-reject" onclick="reviewVariant(${v.id}, 'reject')">Reject</button>` : ""}
            <button class="btn btn-sm btn-secondary" onclick="scheduleVariant(${v.id}, 0)">Schedule Now</button>
            <button class="btn btn-sm btn-primary" onclick="scheduleVariant(${v.id}, 2)">Schedule +2m</button>
          </div>
        </div>
        <div class="item-body">${escapeHtml(v.rendered_text)}</div>
      </div>`;
    })
    .join("");
}

function renderSlots() {
  const tbody = $("slotsTableBody");
  if (state.slots.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted">No scheduled slots yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = state.slots
    .map((s) => {
      const linkHtml = s.live_url
        ? `<a href="${escapeHtml(s.live_url)}" target="_blank" rel="noopener">View</a>`
        : "—";
      return `
      <tr>
        <td class="mono">#${s.id}</td>
        <td>Variant #${s.variant_id} · <span class="badge badge-platform">${escapeHtml(s.platform)}</span></td>
        <td class="mono">${escapeHtml(s.scheduled_for)}</td>
        <td><span class="badge badge-${escapeHtml(s.status)}">${escapeHtml(s.status)}</span></td>
        <td>${s.attempt_count}/${s.max_attempts}</td>
        <td class="mono">${escapeHtml(s.idempotency_key.slice(0, 12))}…</td>
        <td class="actions">
          ${linkHtml}
          <button class="btn btn-sm btn-ghost" onclick="publishNow(${s.id})">Retry/Publish</button>
        </td>
      </tr>`;
    })
    .join("");
}

function renderHistory() {
  const tbody = $("historyTableBody");
  if (state.history.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted">No publish attempts recorded yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = state.history
    .map(
      (h) => `
      <tr>
        <td class="mono">${escapeHtml(h.created_at)}</td>
        <td class="mono">#${h.slot_id}</td>
        <td><code>${escapeHtml(h.adapter)}</code></td>
        <td>${h.attempt_number}</td>
        <td><span class="badge badge-${escapeHtml(h.outcome)}">${escapeHtml(h.outcome)}</span></td>
        <td class="mono">${escapeHtml(h.worker_id)}</td>
        <td>
          ${h.live_url ? `<a href="${escapeHtml(h.live_url)}" target="_blank" rel="noopener">Link</a> ` : ""}
          ${h.error_message ? `<span class="muted">${escapeHtml(h.error_message)}</span>` : ""}
        </td>
      </tr>`
    )
    .join("");
}

function renderMocks() {
  const container = $("mockList");
  if (state.mockPosts.length === 0) {
    container.innerHTML = `<p class="muted">No mock posts published yet.</p>`;
    return;
  }
  container.innerHTML = state.mockPosts
    .map(
      (m) => `
      <div class="item-card">
        <div class="item-top">
          <div>
            <span class="badge badge-published">${escapeHtml(m.adapter)}</span>
            <span class="muted"> · Slot #${m.slot_id} · ${escapeHtml(m.created_at)}</span>
          </div>
          <a class="btn btn-sm btn-ghost" href="/mock-preview/${m.id}" target="_blank" rel="noopener">Open Preview</a>
        </div>
        <div class="item-body">${escapeHtml(m.rendered_text)}</div>
      </div>`
    )
    .join("");
}

async function refreshAll() {
  const [config, posts, variants, slots, history, mockPosts] = await Promise.all([
    api("/api/config"),
    api("/api/posts"),
    api("/api/variants"),
    api("/api/slots"),
    api("/api/history"),
    api("/api/mock-posts"),
  ]);
  state.config = config;
  state.posts = posts;
  state.variants = variants;
  state.slots = slots;
  state.history = history;
  state.mockPosts = mockPosts;

  renderAdapters();
  renderStats();
  renderPostSelect();
  renderPosts();
  renderVariants();
  renderSlots();
  renderHistory();
  renderMocks();
}

window.generateVariants = async (postId) => {
  try {
    const created = await api(`/api/posts/${postId}/generate`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    showToast(`Generated ${created.length} validated variant(s) for post #${postId}.`);
    await refreshAll();
  } catch (err) {
    showToast(err.message, true);
  }
};

window.reviewVariant = async (variantId, action) => {
  try {
    await api(`/api/variants/${variantId}/${action}`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    showToast(`Variant #${variantId} ${action === "approve" ? "approved" : "rejected"}.`);
    await refreshAll();
  } catch (err) {
    showToast(err.message, true);
  }
};

window.scheduleVariant = async (variantId, offsetMinutes) => {
  try {
    const slot = await api("/api/slots", {
      method: "POST",
      body: JSON.stringify({
        variant_id: variantId,
        scheduled_for: isoMinutesFromNow(offsetMinutes),
      }),
    });
    showToast(`Scheduled slot #${slot.id} (${slot.scheduled_for}).`);
    await refreshAll();
  } catch (err) {
    showToast(`HTTP ${err.status || ""}: ${err.message}`, true);
  }
};

window.publishNow = async (slotId) => {
  try {
    const result = await api(`/api/slots/${slotId}/publish-now`, { method: "POST" });
    showToast(`Slot #${slotId} -> ${result.outcome} via ${result.adapter}.`);
    await refreshAll();
  } catch (err) {
    showToast(err.message, true);
  }
};

window.openEdit = (variantId) => {
  const variant = state.variants.find((v) => v.id === variantId);
  if (!variant) return;
  state.editingVariantId = variantId;
  $("editVariantLabel").textContent = `#${variantId} (${variant.platform})`;
  $("editBody").value = variant.body;
  $("editTags").value = variant.hashtags.join(", ");
  $("editError").classList.add("hidden");
  $("editDialog").showModal();
};

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.ingestMode = btn.dataset.tab;
    $("markdownPane").classList.toggle("hidden", state.ingestMode !== "markdown");
    $("urlPane").classList.toggle("hidden", state.ingestMode !== "url");
  });
});

$("ingestForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = { title: $("postTitle").value.trim() || null };
  if (state.ingestMode === "url") {
    payload.url = $("postUrl").value.trim();
  } else {
    payload.markdown = $("postMarkdown").value.trim();
  }
  try {
    const post = await api("/api/posts", { method: "POST", body: JSON.stringify(payload) });
    showToast(`Ingested post #${post.id}: ${post.title}`);
    $("ingestForm").reset();
    await refreshAll();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("manualVariantForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const box = $("validationFeedback");
  box.classList.add("hidden");
  const postId = Number($("manualPostSelect").value);
  if (!postId) {
    showToast("Ingest a post first.", true);
    return;
  }
  const hashtags = $("manualTags")
    .value.split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  try {
    const variant = await api("/api/variants", {
      method: "POST",
      body: JSON.stringify({
        post_id: postId,
        platform: $("manualPlatform").value,
        body: $("manualBody").value,
        hashtags,
      }),
    });
    showToast(`Saved draft variant #${variant.id} for ${variant.platform}.`);
    $("manualVariantForm").reset();
    await refreshAll();
  } catch (err) {
    const rules = err.payload?.broken_rules?.join(", ");
    box.textContent = rules
      ? `Blocked (HTTP ${err.status}) — broken rules: ${rules}\n${err.message}`
      : `Blocked (HTTP ${err.status}): ${err.message}`;
    box.classList.remove("hidden");
  }
});

$("editForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errBox = $("editError");
  errBox.classList.add("hidden");
  const hashtags = $("editTags")
    .value.split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  try {
    await api(`/api/variants/${state.editingVariantId}`, {
      method: "PATCH",
      body: JSON.stringify({ body: $("editBody").value, hashtags }),
    });
    $("editDialog").close();
    showToast(`Updated variant #${state.editingVariantId} (status reset to draft).`);
    await refreshAll();
  } catch (err) {
    errBox.textContent = err.message;
    errBox.classList.remove("hidden");
  }
});

$("cancelEditBtn").addEventListener("click", () => $("editDialog").close());
$("variantStatusFilter").addEventListener("change", renderVariants);

$("runWorkerBtn").addEventListener("click", async () => {
  try {
    const res = await api("/api/worker/run-once", { method: "POST" });
    showToast(`Worker tick processed ${res.processed} slot(s).`);
    await refreshAll();
  } catch (err) {
    showToast(err.message, true);
  }
});

function getActiveTheme() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function applyTheme(theme, persist = false) {
  document.documentElement.dataset.theme = theme;
  if (persist) {
    try {
      localStorage.setItem("theme", theme);
    } catch (_) {}
  }
  const btn = $("themeToggleBtn");
  if (btn) {
    btn.textContent = theme === "dark" ? "Light mode" : "Dark mode";
    btn.setAttribute("aria-pressed", String(theme === "dark"));
  }
}

const initialTheme = getActiveTheme();
applyTheme(initialTheme, false);

$("themeToggleBtn").addEventListener("click", () => {
  applyTheme(getActiveTheme() === "dark" ? "light" : "dark", true);
});

const systemDarkMq = window.matchMedia("(prefers-color-scheme: dark)");
systemDarkMq.addEventListener("change", (e) => {
  try {
    if (!localStorage.getItem("theme")) {
      applyTheme(e.matches ? "dark" : "light", false);
    }
  } catch (_) {}
});

refreshAll().catch((err) => showToast(`Failed to load dashboard: ${err.message}`, true));
setInterval(() => {
  refreshAll().catch(() => {});
}, 10_000);
