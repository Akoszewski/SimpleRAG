const api = new URL("./api/", location.href);
const $ = (id) => document.getElementById(id);
const question = $("question");
const pdf = $("pdf");
const url = $("url");
const splitMethod = $("split-method");
const chunkSize = $("chunk-size");
const chunkOverlap = $("chunk-overlap");
const chunkReset = $("chunk-reset");
let settings;
let sources = [];
let asking = false;
let adding = false;
let removing = false;
let quotaSequence = 0;
const format = new Intl.NumberFormat("en-US");

async function request(path, options) {
  const response = await fetch(new URL(path, api), { cache: "no-store", ...options });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error ?? "The request could not be completed.");
  return result;
}

function updateControls() {
  const questionSize = question.value.length;
  const questionLimit = settings?.limits.questionChars;
  const sourceBusy = adding || removing;
  $("question-count").textContent = questionLimit ? `${format.format(questionSize)} / ${format.format(questionLimit)} characters` : "";
  $("ask").disabled = asking || removing || !settings?.configured || !settings.remaining ||
    !sources.length || !question.value.trim() || questionSize > questionLimit;
  $("add-pdf").disabled = sourceBusy || !settings || !pdf.files.length;
  $("add-url").disabled = sourceBusy || !settings || !url.value.trim();
  $("preview-pdf").disabled = $("add-pdf").disabled;
  $("preview-url").disabled = $("add-url").disabled;
  for (const control of [splitMethod, chunkSize, chunkOverlap, chunkReset]) {
    control.disabled = sourceBusy || !settings?.chunking;
  }
  pdf.disabled = url.disabled = sourceBusy;
  for (const button of $("sources").querySelectorAll("button")) {
    button.disabled = sourceBusy || asking;
  }
}

function updateOverlapLimit() {
  const { chunkOverlap: bounds, maxOverlapDivisor } = settings.chunking;
  chunkOverlap.max = Math.min(bounds.max, Math.floor(chunkSize.valueAsNumber / maxOverlapDivisor));
}

function resetChunking() {
  splitMethod.value = settings.chunking.defaultSplitMethod;
  for (const [field, bounds] of [[chunkSize, settings.chunking.chunkSize], [chunkOverlap, settings.chunking.chunkOverlap]]) {
    field.min = bounds.min;
    field.max = bounds.max;
    field.value = bounds.default;
    field.disabled = false;
  }
  updateOverlapLimit();
  chunkReset.disabled = false;
  $("chunk-preview").hidden = true;
}

async function refreshQuota() {
  const sequence = ++quotaSequence;
  try {
    const current = await request("quota");
    if (sequence !== quotaSequence) return;
    const initializeChunking = !settings?.chunking && current.chunking;
    settings = current;
    if (initializeChunking) resetChunking();
    const { limits } = settings;
    question.maxLength = limits.questionChars;
    question.disabled = false;
    url.maxLength = limits.urlChars;
    $("remaining").textContent = settings.remaining;
    $("daily-limit").textContent = settings.limit;
    $("quota-note").textContent = settings.configured
      ? "Shared quota resets at midnight (Warsaw time)."
      : "The model is temporarily unavailable.";
    const pdfSize = format.format(limits.pdfBytes / (1024 * 1024));
    $("source-limits").textContent = `PDFs up to ${pdfSize} MB. Up to ${format.format(limits.sourceTextChars)} characters per source.`;
    updateControls();
  } catch {
    if (sequence === quotaSequence) $("quota-note").textContent = "Could not refresh the quota.";
  }
}

function renderSources(container, items, citedNumbers = null) {
  container.replaceChildren();
  container.hidden = !items.length;
  container.classList.toggle("excerpt-cards", citedNumbers !== null);
  for (const source of items) {
    const item = document.createElement("li");
    if (citedNumbers !== null) {
      const cited = citedNumbers.has(source.number);
      item.className = cited ? "excerpt-card excerpt-card--cited" : "excerpt-card";
      const header = document.createElement("div");
      header.className = "excerpt-card__header";
      const number = document.createElement("strong");
      number.className = "excerpt-card__number";
      number.textContent = `[${source.number}]`;
      const badge = document.createElement("span");
      badge.className = cited ? "excerpt-card__badge excerpt-card__badge--cited" : "excerpt-card__badge";
      badge.textContent = cited ? "Cited" : "Context";
      header.append(number, badge);
      if (typeof source.score === "number") {
        const score = document.createElement("span");
        score.className = "excerpt-card__score";
        score.textContent = `Cosine score: ${source.score.toFixed(4)}`;
        header.append(score);
      }
      item.append(header);
      const title = document.createElement("div");
      title.className = "excerpt-card__title";
      if (source.url) {
        const link = document.createElement("a");
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noreferrer";
        link.textContent = source.title;
        title.append(link);
      } else {
        title.textContent = source.title;
      }
      if (source.page) title.append(` · p. ${source.page}`);
      item.append(title);
      if (source.text) {
        const excerpt = document.createElement("blockquote");
        excerpt.className = "source-excerpt";
        excerpt.textContent = source.text;
        item.append(excerpt);
      }
    } else {
      if (source.number) item.append(`[${source.number}] `);
      if (source.url) {
        const link = document.createElement("a");
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noreferrer";
        link.textContent = source.title;
        item.append(link);
      } else {
        item.append(source.title);
      }
      if (source.id) {
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "remove-source";
        remove.textContent = "Remove";
        remove.setAttribute("aria-label", `Remove ${source.title}`);
        remove.addEventListener("click", () => removeSource(source));
        item.append(" ", remove);
      }
      if (source.page && source.number) item.append(`, p. ${source.page}`);
    }
    container.append(item);
  }
}

async function refreshSources() {
  ({ sources } = await request("sources"));
  renderSources($("sources"), sources);
  updateControls();
}

function showStatus(id, message, error = false) {
  const element = $(id);
  element.hidden = !message;
  element.classList.toggle("error", error);
  element.textContent = message;
}

async function removeSource(source) {
  if (adding || removing || asking) return;
  removing = true;
  updateControls();
  showStatus("source-status", "Removing source…");
  try {
    await request(`sources/${encodeURIComponent(source.id)}`, { method: "DELETE" });
    sources = sources.filter(({ id }) => id !== source.id);
    renderSources($("sources"), sources);
    try {
      await refreshSources();
      showStatus("source-status", `Removed “${source.title}”.`);
    } catch {
      showStatus("source-status", `Removed “${source.title}”, but could not refresh the source list.`, true);
    }
  } catch (error) {
    showStatus("source-status", `Could not remove “${source.title}”. ${error.message}`, true);
  } finally {
    removing = false;
    updateControls();
  }
}

function renderPreview(result) {
  let summary = `${format.format(result.count)} chunks. Showing the first ${result.examples.length}.`;
  if (result.examples.some((example) => example.overlap)) summary += " Overlap is highlighted.";
  if (result.truncated) {
    summary += ` Only the first ${format.format(settings.limits.sourceTextChars)} characters of the article are included.`;
  }
  $("preview-summary").textContent = summary;
  $("preview-chunks").replaceChildren(...result.examples.map((example) => {
    const item = document.createElement("li");
    const snippet = document.createElement("pre");
    if (example.page) item.append(`Page ${example.page}`);
    if (example.overlap) {
      const mark = document.createElement("mark");
      mark.textContent = example.overlap;
      snippet.append(mark);
    }
    snippet.append(example.text);
    item.append(snippet);
    return item;
  }));
  $("chunk-preview").hidden = false;
}

async function submitSource(event, field, value) {
  event.preventDefault();
  if (adding || removing || !settings || !value) return;
  if (!chunkSize.reportValidity() || !chunkOverlap.reportValidity()) return;
  if (field === "pdf" && value.size > settings.limits.pdfBytes) {
    const limit = format.format(settings.limits.pdfBytes / (1024 * 1024));
    showStatus("source-status", `The PDF must be ${limit} MB or smaller.`, true);
    return;
  }
  if (field === "url" && value.length > settings.limits.urlChars) {
    showStatus("source-status", "The URL is too long.", true);
    return;
  }
  const preview = event.submitter?.value === "preview";
  const body = new FormData();
  body.append(field, value);
  if (!chunkSize.disabled) {
    body.append("splitMethod", splitMethod.value);
    body.append("chunkSize", chunkSize.value);
    body.append("chunkOverlap", chunkOverlap.value);
  }
  if (preview) body.append("action", "preview");
  adding = true;
  updateControls();
  $("chunk-preview").hidden = true;
  showStatus("source-status", preview ? "Preparing preview…" : "Adding source…");
  try {
    const result = await request("sources", { method: "POST", body });
    if (preview) {
      showStatus("source-status", "");
      renderPreview(result);
    } else {
      await refreshSources();
      event.target.reset();
      showStatus("source-status", result.message);
    }
  } catch (error) {
    showStatus("source-status", error.message, true);
  } finally {
    adding = false;
    updateControls();
  }
}

$("pdf-form").addEventListener("submit", (event) => submitSource(event, "pdf", pdf.files[0]));
$("url-form").addEventListener("submit", (event) => submitSource(event, "url", url.value.trim()));
$("question-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if ($("ask").disabled) return;
  asking = true;
  updateControls();
  showStatus("answer", "Waiting for an answer…");
  $("citations-heading").hidden = true;
  renderSources($("citations"), []);
  try {
    const result = await request("ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: question.value }),
    });
    showStatus("answer", result.answer);
    const citedNumbers = new Set(result.sources
      .filter(({ number }) => result.answer.includes(`[${number}]`))
      .map(({ number }) => number));
    const heading = $("citations-heading");
    heading.textContent = "Source excerpts sent to the model";
    heading.hidden = !result.sources.length;
    renderSources($("citations"), result.sources, citedNumbers);
  } catch (error) {
    showStatus("answer", error.message, true);
  } finally {
    asking = false;
    updateControls();
    refreshQuota();
  }
});

question.addEventListener("input", updateControls);
chunkSize.addEventListener("input", updateOverlapLimit);
chunkReset.addEventListener("click", resetChunking);
pdf.addEventListener("change", updateControls);
url.addEventListener("input", updateControls);
for (const field of [pdf, url, splitMethod, chunkSize, chunkOverlap]) {
  field.addEventListener("input", () => { $("chunk-preview").hidden = true; });
}
window.addEventListener("focus", refreshQuota);
setInterval(refreshQuota, 3000);
refreshQuota();
refreshSources().catch((error) => showStatus("source-status", error.message, true));
