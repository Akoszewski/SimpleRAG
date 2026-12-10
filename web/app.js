const api = new URL("./api/", location.href);
const $ = (id) => document.getElementById(id);
const question = $("question");
const pdf = $("pdf");
const url = $("url");
let settings;
let sources = [];
let asking = false;
let adding = false;
let quotaSequence = 0;
const format = new Intl.NumberFormat("pl-PL");

async function request(path, options) {
  const response = await fetch(new URL(path, api), { cache: "no-store", ...options });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error ?? "Nie udało się wykonać żądania.");
  return result;
}

function updateControls() {
  const questionSize = question.value.length;
  const questionLimit = settings?.limits.questionChars;
  $("question-count").textContent = questionLimit ? `${format.format(questionSize)} / ${format.format(questionLimit)} znaków` : "";
  $("ask").disabled = asking || !settings?.configured || !settings.remaining ||
    !sources.length || !question.value.trim() || questionSize > questionLimit;
  $("add-pdf").disabled = adding || !settings || !pdf.files.length;
  $("add-url").disabled = adding || !settings || !url.value.trim();
}

async function refreshQuota() {
  const sequence = ++quotaSequence;
  try {
    const current = await request("quota");
    if (sequence !== quotaSequence) return;
    settings = current;
    const { limits } = settings;
    question.maxLength = limits.questionChars;
    question.disabled = false;
    url.maxLength = limits.urlChars;
    $("remaining").textContent = settings.remaining;
    $("daily-limit").textContent = settings.limit;
    $("quota-note").textContent = settings.configured
      ? "Wspólny limit odnawia się o północy."
      : "Model jest chwilowo niedostępny.";
    const pdfSize = format.format(limits.pdfBytes / (1024 * 1024));
    $("source-limits").textContent = `PDF do ${pdfSize} MB. Do ${format.format(limits.sourceTextChars)} znaków na źródło.`;
    updateControls();
  } catch {
    if (sequence === quotaSequence) $("quota-note").textContent = "Brak aktualnych danych o limicie.";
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
    if (source.page && source.number) item.append(`, s. ${source.page}`);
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
  if (field === "pdf" && value.size > settings.limits.pdfBytes) {
    const limit = format.format(settings.limits.pdfBytes / (1024 * 1024));
    showStatus("source-status", `PDF może mieć maksymalnie ${limit} MB.`, true);
    return;
  }
  if (field === "url" && value.length > settings.limits.urlChars) {
    showStatus("source-status", "Adres jest zbyt długi.", true);
    return;
  }
  adding = true;
  updateControls();
  showStatus("source-status", "Dodawanie źródła…");
  try {
    const body = new FormData();
    body.append(field, value);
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
  showStatus("answer", "Oczekiwanie na odpowiedź…");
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
pdf.addEventListener("change", updateControls);
url.addEventListener("input", updateControls);
window.addEventListener("focus", refreshQuota);
setInterval(refreshQuota, 3000);
refreshQuota();
refreshSources().catch((error) => showStatus("source-status", error.message, true));
