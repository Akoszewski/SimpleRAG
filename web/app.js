const api = new URL("./api/", location.href);
const $ = (id) => document.getElementById(id);
const question = $("question");
const pdf = $("pdf");
const url = $("url");
const chunkSize = $("chunk-size");
const chunkOverlap = $("chunk-overlap");
const chunkReset = $("chunk-reset");
let settings;
let sources = [];
let asking = false;
let adding = false;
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
  $("question-count").textContent = questionLimit ? `${format.format(questionSize)} / ${format.format(questionLimit)} characters` : "";
  $("ask").disabled = asking || !settings?.configured || !settings.remaining ||
    !sources.length || !question.value.trim() || questionSize > questionLimit;
  $("add-pdf").disabled = adding || !settings || !pdf.files.length;
  $("add-url").disabled = adding || !settings || !url.value.trim();
}

function updateOverlapLimit() {
  const { chunkOverlap: bounds, maxOverlapDivisor } = settings.chunking;
  chunkOverlap.max = Math.min(bounds.max, Math.floor(chunkSize.valueAsNumber / maxOverlapDivisor));
}

function resetChunking() {
  for (const [field, bounds] of [[chunkSize, settings.chunking.chunkSize], [chunkOverlap, settings.chunking.chunkOverlap]]) {
    field.min = bounds.min;
    field.max = bounds.max;
    field.value = bounds.default;
    field.disabled = false;
  }
  updateOverlapLimit();
  chunkReset.disabled = false;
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

function renderSources(container, items) {
  container.replaceChildren();
  container.hidden = !items.length;
  for (const source of items) {
    const item = document.createElement("li");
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
    if (source.page && source.number) item.append(`, p. ${source.page}`);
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

async function addSource(event, field, value) {
  event.preventDefault();
  if (adding || !settings || !value) return;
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
  adding = true;
  updateControls();
  showStatus("source-status", "Adding source…");
  try {
    const body = new FormData();
    body.append(field, value);
    if (!chunkSize.disabled) {
      body.append("chunkSize", chunkSize.value);
      body.append("chunkOverlap", chunkOverlap.value);
    }
    const result = await request("sources", { method: "POST", body });
    await refreshSources();
    event.target.reset();
    showStatus("source-status", result.message);
  } catch (error) {
    showStatus("source-status", error.message, true);
  } finally {
    adding = false;
    updateControls();
  }
}

$("pdf-form").addEventListener("submit", (event) => addSource(event, "pdf", pdf.files[0]));
$("url-form").addEventListener("submit", (event) => addSource(event, "url", url.value.trim()));
$("question-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if ($("ask").disabled) return;
  asking = true;
  updateControls();
  showStatus("answer", "Waiting for an answer…");
  renderSources($("citations"), []);
  try {
    const result = await request("ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: question.value }),
    });
    showStatus("answer", result.answer);
    renderSources($("citations"), result.sources.filter(({ number }) => result.answer.includes(`[${number}]`)));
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
window.addEventListener("focus", refreshQuota);
setInterval(refreshQuota, 3000);
refreshQuota();
refreshSources().catch((error) => showStatus("source-status", error.message, true));
