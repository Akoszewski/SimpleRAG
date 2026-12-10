"use client";

import { useCallback, useEffect, useRef, useState } from "react";

const API = "/rag/api";

async function request(path, options) {
  const response = await fetch(API + path, { cache: "no-store", ...options });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error ?? "Nie udało się połączyć z serwerem.");
  return result;
}

export default function Home() {
  const [quota, setQuota] = useState(null);
  const [quotaStale, setQuotaStale] = useState(false);
  const [sources, setSources] = useState([]);
  const [sourceReady, setSourceReady] = useState(false);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState(null);
  const [asking, setAsking] = useState(false);
  const [askError, setAskError] = useState("");
  const [mode, setMode] = useState("pdf");
  const [pdf, setPdf] = useState(null);
  const [url, setUrl] = useState("");
  const [adding, setAdding] = useState(false);
  const [sourceNote, setSourceNote] = useState(null);
  const fileInput = useRef(null);
  const quotaRequest = useRef(0);

  const refreshQuota = useCallback(async () => {
    const sequence = ++quotaRequest.current;
    try {
      const current = await request("/quota");
      if (sequence === quotaRequest.current) {
        setQuota(current);
        setQuotaStale(false);
      }
    } catch {
      if (sequence === quotaRequest.current) setQuotaStale(true);
    }
  }, []);

  const refreshSources = useCallback(async () => {
    const result = await request("/sources");
    setSources(result.sources);
    setSourceReady(true);
  }, []);

  useEffect(() => {
    const startup = setTimeout(() => {
      refreshQuota();
      refreshSources().catch((error) => setSourceNote({ text: error.message, error: true }));
    }, 0);
    const interval = setInterval(refreshQuota, 3000);
    window.addEventListener("focus", refreshQuota);
    return () => {
      clearTimeout(startup);
      clearInterval(interval);
      window.removeEventListener("focus", refreshQuota);
    };
  }, [refreshQuota, refreshSources]);

  async function addSource(event) {
    event.preventDefault();
    if (adding) return;
    if (!sourceReady) {
      try {
        await refreshSources();
        setSourceNote(null);
      } catch (error) {
        setSourceNote({ text: error.message, error: true });
        return;
      }
    }
    const form = new FormData();
    if (mode === "pdf" && pdf) form.append("pdf", pdf);
    else if (mode === "url" && url.trim()) form.append("url", url.trim());
    else return;
    setAdding(true);
    setSourceNote(null);
    try {
      const result = await request("/sources", { method: "POST", body: form });
      await refreshSources();
      setSourceNote({ text: result.message });
      setPdf(null);
      setUrl("");
      if (fileInput.current) fileInput.current.value = "";
    } catch (error) {
      setSourceNote({ text: error.message, error: true });
    } finally {
      setAdding(false);
    }
  }

  async function ask(event) {
    event.preventDefault();
    if (asking || !question.trim()) return;
    setAsking(true);
    setAskError("");
    setAnswer(null);
    try {
      setAnswer(await request("/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question }),
      }));
    } catch (error) {
      setAskError(error.message);
    } finally {
      setAsking(false);
      refreshQuota();
    }
  }

  const modelUnavailable = quota?.configured === false;
  const exhausted = quota?.remaining === 0;
  const cited = answer?.sources.filter(({ number }) => answer.answer.includes(`[${number}]`)) ?? [];

  return (
    <>
      <header className="top">
        <div className="frame masthead">
          <div className="wordmark">Czytelnia<span>.</span></div>
          <div className="budget">
            <div className="budget-title">Pozostałe zapytania</div>
            <div className="budget-row">
              <strong>{quota?.remaining ?? "–"}</strong><span> / {quota?.limit ?? 100}</span>
              <meter min="0" max={quota?.limit ?? 100} value={quota?.remaining ?? 0} aria-label="Pozostałe zapytania" />
            </div>
            <small>{quotaStale ? "Oczekiwanie na aktualizację" : "Wspólny limit · reset o północy"}</small>
          </div>
        </div>
      </header>

      <main className="frame">
        <h1>Zapytaj swoje źródła</h1>
        <div className="workspace">
          <form className="panel question" onSubmit={ask}>
            <label className="heading" htmlFor="question">Pytanie</label>
            <textarea id="question" placeholder="Co chcesz znaleźć w dokumentach?" value={question}
              maxLength={2000} onChange={(event) => setQuestion(event.target.value)} />
            <div className="question-actions">
              <span className="muted">{quota?.model.split("/").at(-1)}</span>
              <button disabled={asking || modelUnavailable || exhausted || !sources.length || !question.trim()}>
                {asking ? "Wysyłanie…" : "Zapytaj"} <span aria-hidden="true">→</span>
              </button>
            </div>
            {modelUnavailable && <p className="notice">Odpowiedzi będą dostępne po skonfigurowaniu klucza OpenRouter na serwerze.</p>}
            {exhausted && <p className="notice">Limit na dziś został wykorzystany.</p>}
          </form>

          <aside className="panel sources">
            <h2>Źródła <span className="source-count">{sources.length}</span></h2>
            <form onSubmit={addSource}>
              <div className="switch" aria-label="Rodzaj źródła">
                <button type="button" aria-pressed={mode === "pdf"} disabled={adding} onClick={() => setMode("pdf")}>Plik PDF</button>
                <button type="button" aria-pressed={mode === "url"} disabled={adding} onClick={() => setMode("url")}>Adres URL</button>
              </div>
              {mode === "pdf" ? (
                <div>
                  <label className="file">
                    <input ref={fileInput} type="file" accept=".pdf,application/pdf" disabled={adding}
                      onChange={(event) => setPdf(event.target.files[0] ?? null)} />
                    <span>{pdf?.name ?? "Wybierz PDF"}</span>
                  </label>
                  <small className="muted">Do 10 MB · PDF z tekstem</small>
                </div>
              ) : (
                <input className="url" type="url" aria-label="Adres artykułu" placeholder="https://…" maxLength={2048}
                  disabled={adding} value={url} onChange={(event) => setUrl(event.target.value)} />
              )}
              <button className="add" disabled={adding || (mode === "pdf" ? !pdf : !url.trim())}>
                {adding ? "Dodawanie…" : "Dodaj źródło"}
              </button>
              {sourceNote && <p className={sourceNote.error ? "notice" : "muted"} role="status">{sourceNote.text}</p>}
            </form>
            {sources.length > 0 && (
              <ul className="source-list">
                {sources.map((source) => <li key={source.id}>
                  {source.url ? <a href={source.url} target="_blank" rel="noreferrer">{source.title}</a> : source.title}
                </li>)}
              </ul>
            )}
          </aside>

          <section className="panel answer" aria-labelledby="answer-title" aria-busy={asking}>
            <h2 id="answer-title">Odpowiedź</h2>
            <div aria-live="polite">
              {asking && <p className="muted">Model przygotowuje odpowiedź…</p>}
              {askError && <p className="notice">{askError}</p>}
              {!asking && !answer && !askError && <p className="muted">Odpowiedź pojawi się po wysłaniu pytania.</p>}
              {answer && <p className="answer-text">{answer.answer}</p>}
            </div>
            {cited.length > 0 && <ul className="citations">
              {cited.map((source) => <li key={source.number}>
                <span>[{source.number}] </span>
                {source.url ? <a href={source.url} target="_blank" rel="noreferrer">{source.title}</a> : source.title}
                {source.page && `, s. ${source.page}`}
              </li>)}
            </ul>}
          </section>
        </div>
      </main>
    </>
  );
}
