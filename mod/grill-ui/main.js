// Grill UI native Herdr app mod — thin client over the local grill-ui HTTP API.
// Three columns: rounds/questions | active question & answer | isolated discussion chat.
import { View, div } from "gpui-kit";
import {
  v_flex, h_flex, TextView, TextareaState, Textarea, InputState, Input, ScrollHandle,
  h_resizable, resizable_panel,
} from "gpui-base";
import {
  checking, notify, nextCommand, props, shared, setShared, spaces, theme, window as win,
} from "herdr";
import { GrillClient } from "./api.js";

const WIDTHS_KEY = "grill-ui.widths";

const MODES = {
  single: "Один вариант",
  multiple: "Несколько вариантов",
  text: "Свободный ответ",
};
const WAITING_TEXT = "Агент готовит следующий раунд. Прошлые вопросы и их чаты доступны в списке слева.";
const FINISHED_TEXT = "Grill завершён. Ответы и чаты только для чтения.";
const SPINNER_FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];

function openRound(state) {
  if (!state?.rounds?.length) return null;
  const last = state.rounds[state.rounds.length - 1];
  return state.submitted_rounds.includes(last.id) ? null : last;
}

function locateQuestion(state, qid) {
  if (!state || !qid) return null;
  for (let i = 0; i < state.rounds.length; i++) {
    const doc = state.rounds[i];
    for (const q of doc.questions) {
      if (q.id === qid) return { roundIndex: i + 1, doc, q };
    }
  }
  return null;
}

function formatElapsed(startedAt) {
  if (!startedAt) return "";
  const sec = Math.max(0, Math.floor(Date.now() / 1000 - startedAt));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function runtimeLabel(rt) {
  if (!rt) return "—";
  const h = rt.harness === "claude" ? "Claude" : rt.harness === "codex" ? "Codex" : (rt.harness || "?");
  return `${h} · ${rt.model || "?"} (${rt.effort || "?"})`;
}

function detectSpaceMachine(tabId) {
  for (const s of spaces()) {
    if (s.tabs.some((t) => t.id === tabId || t.id.endsWith(`/${tabId}`))) {
      return s.machine ?? null;
    }
  }
  return null;
}

export default class GrillMod extends View {
  init(_props, cx) {
    const p = props() ?? {};
    this.session = p.session ?? null;
    this.machine = p.machine ?? (p.tab ? detectSpaceMachine(p.tab) : null);
    this.client = this.session ? new GrillClient(this.session, this.machine) : null;

    this.state = null;
    this.catalog = { ready: false, harnesses: {} };
    this.catalogChecked = 0;
    this.qid = null;
    this.unfolded = new Set();
    this.dirty = new Set();
    this.draftDirty = new Set();
    this.busy = false;
    this.polling = false;
    this.pollPaused = false;
    this.loading = Boolean(this.session);
    this.error = null;
    this.statusText = "";
    this.statusError = false;
    this.submitNotice = null;
    this.notifiedFile = null;
    this.reopenEditing = false;
    this.showList = true;
    this.showChat = false;
    this.expandedChat = false;
    this.showAgentPicker = false;
    this.customModelOpen = false;
    this.size = { width: 820, height: 760 };
    this.widths = { list: 220, chat: 360, ...(shared(WIDTHS_KEY) || {}) };
    this.navZone = "options"; // "list" | "options"
    this.optIndex = 0;
    this.focusedInput = null; // "answer" | "message" | "reopen" | "customModel" | null
    this.syncingEditor = false;
    this.lastChatCount = 0;

    this.handle = cx.focus_handle();
    this.listScroll = ScrollHandle.new();
    this.centerScroll = ScrollHandle.new();
    this.chatScroll = ScrollHandle.new();

    const trackFocus = (state, name) => {
      state.on("focus", (_e, cx) => { this.focusedInput = name; cx.notify(); });
      state.on("blur", (_e, cx) => { if (this.focusedInput === name) this.focusedInput = null; cx.notify(); });
    };

    this.answerInput = TextareaState.new({ placeholder: "Свободный ответ или оговорки… (Ctrl+Enter — подтвердить)" });
    this.answerInput.set_auto_grow(3, 9);
    this.answerInput.on("change", (_e, cx) => this.onAnswerChange(cx));
    this.answerInput.on("submit", (e, cx) => {
      if (e.secondary) this.confirmCurrent(cx);
    });
    trackFocus(this.answerInput, "answer");

    this.reopenInput = TextareaState.new({ placeholder: "Что изменилось и почему нужно пересмотреть ответ?" });
    this.reopenInput.set_auto_grow(2, 6);
    this.reopenInput.on("submit", (e, cx) => {
      if (e.secondary) this.saveReopen(cx);
    });
    trackFocus(this.reopenInput, "reopen");

    this.messageInput = TextareaState.new({ placeholder: "Вопрос для отдельного обсуждения… (Ctrl+Enter — отправить)" });
    this.messageInput.set_auto_grow(2, 6);
    this.messageInput.on("change", (_e, cx) => this.onDraftChange(cx));
    this.messageInput.on("submit", (e, cx) => {
      if (e.secondary) this.sendChat(false, cx);
    });
    trackFocus(this.messageInput, "message");

    this.customModelInput = InputState.new({ placeholder: "ID модели (Enter — применить)" });
    this.customModelInput.on("submit", (_e, cx) => this.applyCustomModel(cx));
    trackFocus(this.customModelInput, "customModel");

    if (checking()) {
      // Render all views (selected & unselected rows, open question, chat) with an in-memory
      // fixture during `herdr-app check` so every GPUI builder call is validated.
      this.loading = false;
      this.showChat = true;
      this.showAgentPicker = true;
      this.state = {
        rounds: [{
          id: "r1", title: "Check", goal: "Check", context: "Check",
          questions: [
            {
              id: "Q1", title: "Selected sample", body: "Body **md**", recommendation: "Pick A",
              context: "ctx", mode: "single", recommended: ["a"],
              options: [{ id: "a", label: "Option A", description: "Desc" }],
            },
            {
              id: "Q2", title: "Unselected sample", body: "Body 2", recommendation: "Write text",
              context: "ctx", mode: "text", options: [],
            },
          ],
        }],
        submitted_rounds: [], submissions: [], reopen: {}, finished: false,
        runtime: { harness: "codex", model: "m1", effort: "high" },
        answers: {
          Q1: { selected: ["a"], text: "", confirmed: false },
          Q2: { selected: [], text: "", confirmed: false },
        },
        branches: {
          Q1: {
            thread_id: "t1", runtime: { harness: "codex", model: "m1", effort: "high" },
            messages: [{ role: "user", text: "Hi" }, { role: "assistant", text: "Hello **md**" }],
            status: "running", error: null, activity: "думает", started_at: Date.now() / 1000,
            partial: "Streaming…", summary: "Draft", input_draft: "",
          },
          Q2: { thread_id: null, runtime: null, messages: [], status: "idle", error: null, summary: "" },
        },
        numbers: { Q1: 1, Q2: 2 }, notify: null, version: "1",
      };
      this.catalog = { ready: true, harnesses: { codex: { label: "Codex", models: [{ id: "m1", label: "m1", efforts: ["high"] }], efforts: ["high"] } } };
      this.unfolded = new Set([1]);
      this.qid = "Q1";
      return;
    }

    if (this.client) {
      this.boot(cx);
      this.startPolling(cx);
    } else {
      this.loading = false;
      this.error = "Не передан путь к сессии grill (props.session). Откройте через grill.py open --ui herdr-mod.";
    }

    cx.spawn(async (cx) => {
      for (;;) {
        const cmd = await nextCommand();
        if (cmd === "focus") this.handle.focus();
        cx.notify();
      }
    });
  }

  async close() {
    if (!this.client || !this.state || checking()) return;
    try {
      await this.flush();
    } catch {
      // Best-effort flush within Herdr's 250ms close budget.
    }
  }

  // --- Data & polling ---------------------------------------------------------

  startPolling(cx) {
    this.pollPaused = false;
    cx.timer.every(350, (cx) => {
      if (win()?.visible === false) {
        this.pollPaused = true;
        return;
      }
      this.tick(cx);
    });
  }

  boot(cx) {
    cx.spawn(async (cx) => {
      try {
        const latest = await this.client.request("/api/state");
        this.state = latest;
        this.loading = false;
        this.error = null;
        this.unfolded = new Set([this.state.rounds.length]);
        this.pickInitialQuestion();
        this.loadEditorsFromState();
        this.applyNotify(latest.notify, false);
        this.updateStatus();
        await this.fetchCatalog();
      } catch (e) {
        this.loading = false;
        this.error = `Не удалось открыть grill: ${e?.message ?? e}`;
      }
      cx.notify();
    });
  }

  async fetchCatalog() {
    if (!this.client) return;
    this.catalogChecked = Date.now();
    try {
      this.catalog = await this.client.request("/api/catalog");
    } catch {
      // Catalog is optional; model picker degrades gracefully.
    }
  }

  tick(cx) {
    if (!this.client || !this.state || this.polling) return;
    this.polling = true;
    cx.spawn(async (cx) => {
      try {
        await this.flush();
        const ver = this.state?.version ?? "";
        const latest = await this.client.request(`/api/state?since=${encodeURIComponent(ver)}`);
        let changed = false;
        if (latest && !latest.unchanged) {
          this.mergeState(latest);
          changed = true;
        }
        if (!this.catalog.ready && Date.now() - this.catalogChecked > 5000) {
          await this.fetchCatalog();
          changed = true;
        }
        if (this.hasRunningChat()) changed = true; // Keep elapsed counter fresh.
        this.updateStatus();
        if (changed) cx.notify();
      } catch (e) {
        this.setStatus(`Нет связи с сервером: ${e?.message ?? e}`, true);
        cx.notify();
      } finally {
        this.polling = false;
      }
    });
  }

  hasRunningChat() {
    if (!this.state || !this.qid) return false;
    return this.state.branches?.[this.qid]?.status === "running";
  }

  pickInitialQuestion() {
    const cur = openRound(this.state);
    if (!cur) {
      this.qid = null;
      return;
    }
    const pending = cur.questions.find((q) => !this.state.answers[q.id]?.confirmed);
    this.qid = (pending ?? cur.questions[0])?.id ?? null;
  }

  mergeState(latest) {
    const prevRounds = this.state.rounds.length;
    const added = latest.rounds.length > prevRounds;
    for (const [qid, branch] of Object.entries(latest.branches)) {
      if (this.draftDirty.has(qid) && this.state.branches[qid]) {
        branch.input_draft = this.state.branches[qid].input_draft ?? "";
      }
      this.state.branches[qid] = branch;
    }
    for (const [qid, ans] of Object.entries(latest.answers)) {
      if (!this.dirty.has(qid)) {
        this.state.answers[qid] = ans;
      }
    }
    for (const k of ["rounds", "submitted_rounds", "submissions", "reopen", "numbers", "finished", "runtime", "parent_runtime", "notify", "version"]) {
      if (k in latest) this.state[k] = latest[k];
    }
    if (added) {
      this.submitNotice = null;
      this.notifiedFile = null;
      this.reopenEditing = false;
      this.unfolded = new Set([this.state.rounds.length]);
      this.pickInitialQuestion();
      this.loadEditorsFromState();
      const title = this.state.rounds[this.state.rounds.length - 1].title;
      notify({ title: `Grill · Раунд ${this.state.rounds.length}`, body: title, level: "info", timeout: 8000 });
    } else {
      this.applyNotify(latest.notify, true);
    }
    const branch = this.qid ? this.state.branches[this.qid] : null;
    const msgCount = (branch?.messages?.length ?? 0) + (branch?.partial ? 1 : 0);
    if (msgCount !== this.lastChatCount) {
      this.lastChatCount = msgCount;
      this.scrollChatToBottom();
    }
  }

  applyNotify(info, toast = true) {
    if (!info || openRound(this.state)) return;
    this.submitNotice = info.message ?? null;
    if (!toast) return;
    if (["sent", "failed", "none"].includes(info.status) && info.file && info.file !== this.notifiedFile) {
      this.notifiedFile = info.file;
      notify({
        title: info.round_id ? "Ответы Grill отправлены" : "Пересмотр Grill отправлен",
        body: info.message,
        level: info.status === "failed" ? "warning" : "success",
        timeout: 10000,
      });
    }
  }

  async flush() {
    if (!this.client || !this.state) return;
    for (const qid of [...this.dirty]) {
      if (!this.isOpen(qid)) {
        this.dirty.delete(qid);
        continue;
      }
      const snap = JSON.parse(JSON.stringify(this.state.answers[qid]));
      await this.client.request("/api/answer", { question_id: qid, ...snap }, { retry: true });
      if (JSON.stringify(this.state.answers[qid]) === JSON.stringify(snap)) {
        this.dirty.delete(qid);
      }
    }
    for (const qid of [...this.draftDirty]) {
      const snap = this.state.branches[qid]?.input_draft ?? "";
      await this.client.request("/api/draft", { question_id: qid, text: snap }, { retry: true });
      if ((this.state.branches[qid]?.input_draft ?? "") === snap) {
        this.draftDirty.delete(qid);
      }
    }
  }

  isOpen(qid) {
    const cur = openRound(this.state);
    return Boolean(cur && cur.questions.some((q) => q.id === qid));
  }

  setStatus(text, isError = false) {
    this.statusText = text;
    this.statusError = isError;
  }

  updateStatus() {
    if (!this.state) return;
    const cur = openRound(this.state);
    if (this.state.finished) {
      this.setStatus(FINISHED_TEXT, false);
    } else if (!cur) {
      this.setStatus(this.submitNotice || WAITING_TEXT, false);
    } else if (!this.dirty.size && !this.draftDirty.size) {
      const allConfirmed = cur.questions.every((q) => this.state.answers[q.id]?.confirmed);
      this.setStatus(
        allConfirmed
          ? "Все ответы подтверждены. Нажмите «Отправить все ответы»."
          : "Сохранено. Подтвердите каждый вопрос, затем отправьте раунд.",
        false,
      );
    }
  }

  // --- Editor & selection actions --------------------------------------------

  loadEditorsFromState() {
    this.syncingEditor = true;
    try {
      const ans = this.qid ? this.state?.answers?.[this.qid] : null;
      const branch = this.qid ? this.state?.branches?.[this.qid] : null;
      this.answerInput.set_value(ans?.text ?? "");
      this.messageInput.set_value(branch?.input_draft ?? "");
      this.reopenInput.set_value(this.qid ? (this.state?.reopen?.[this.qid] ?? "") : "");
      this.lastChatCount = (branch?.messages?.length ?? 0) + (branch?.partial ? 1 : 0);
    } finally {
      this.syncingEditor = false;
    }
    this.scrollChatToBottom();
  }

  scrollChatToBottom() {
    const branch = this.qid ? this.state?.branches?.[this.qid] : null;
    if (!branch) return;
    const count = branch.messages.length + (branch.partial ? 1 : 0) + (branch.status === "running" ? 1 : 0);
    if (count > 0) this.chatScroll.scroll_to_item(count - 1);
  }

  selectQuestion(qid, cx, { keepZone = false } = {}) {
    if (!this.state || qid === this.qid) return;
    this.reopenEditing = false;
    this.showAgentPicker = false;
    const found = locateQuestion(this.state, qid);
    if (found) this.unfolded.add(found.roundIndex);
    this.qid = qid;
    this.optIndex = 0;
    if (!keepZone) {
      this.navZone = (found?.q?.options?.length ?? 0) > 0 ? "options" : "list";
    }
    this.loadEditorsFromState();
    cx.spawn(async (cx) => {
      try { await this.flush(); } catch {}
      cx.notify();
    });
    cx.notify();
  }

  stepQuestion(delta, cx) {
    if (!this.state) return;
    const all = this.state.rounds.flatMap((r) => r.questions.map((q) => q.id));
    if (!all.length) return;
    const idx = this.qid ? all.indexOf(this.qid) : -1;
    const next = idx < 0 ? 0 : Math.max(0, Math.min(all.length - 1, idx + delta));
    this.selectQuestion(all[next], cx, { keepZone: true });
  }

  activeInputState() {
    if (this.focusedInput === "answer") return this.answerInput;
    if (this.focusedInput === "message") return this.messageInput;
    if (this.focusedInput === "reopen") return this.reopenInput;
    if (this.focusedInput === "customModel") return this.customModelInput;
    return null;
  }

  pasteClipboard(cx) {
    const target = this.activeInputState();
    if (!target) return false;
    const text = cx.read_from_clipboard();
    if (text === undefined || text === "") return true;
    target.replace(text);
    if (this.focusedInput === "answer") this.onAnswerChange(cx);
    else if (this.focusedInput === "message") this.onDraftChange(cx);
    cx.notify();
    return true;
  }

  saveWidths(mode, sizes) {
    if (!Array.isArray(sizes) || !sizes.length) return;
    const next = { ...this.widths };
    if (mode === "lc" && sizes.length >= 2) next.list = Math.round(sizes[0]);
    else if (mode === "cc" && sizes.length >= 2) next.chat = Math.round(sizes[1]);
    else if (mode === "lcc" && sizes.length >= 3) {
      next.list = Math.round(sizes[0]);
      next.chat = Math.round(sizes[2]);
    }
    this.widths = next;
    setShared(WIDTHS_KEY, next);
  }

  onAnswerChange(cx) {
    if (this.syncingEditor || !this.qid || !this.isOpen(this.qid)) return;
    const ans = this.state.answers[this.qid];
    const val = this.answerInput.value();
    if (val === ans.text) return;
    ans.text = val;
    ans.confirmed = false;
    this.dirty.add(this.qid);
    cx.notify();
  }

  onDraftChange(cx) {
    if (this.syncingEditor || !this.qid || !this.state?.branches?.[this.qid]) return;
    const val = this.messageInput.value();
    if (val === (this.state.branches[this.qid].input_draft ?? "")) return;
    this.state.branches[this.qid].input_draft = val;
    this.draftDirty.add(this.qid);
    cx.notify();
  }

  toggleOption(optId, cx) {
    if (!this.qid || !this.isOpen(this.qid)) return;
    const found = locateQuestion(this.state, this.qid);
    if (!found) return;
    const mode = found.q.mode || "single";
    if (mode === "text") return;
    const ans = this.state.answers[this.qid];
    const selected = [...(ans.selected ?? [])];
    if (mode === "multiple") {
      const idx = selected.indexOf(optId);
      if (idx >= 0) selected.splice(idx, 1);
      else selected.push(optId);
    } else {
      if (selected.length === 1 && selected[0] === optId) selected.length = 0;
      else {
        selected.length = 0;
        selected.push(optId);
      }
    }
    ans.selected = selected;
    ans.confirmed = false;
    this.dirty.add(this.qid);
    cx.spawn(async (cx) => {
      try { await this.flush(); } catch {}
      cx.notify();
    });
    cx.notify();
  }

  confirmCurrent(cx) {
    if (!this.qid || !this.isOpen(this.qid)) return;
    const ans = this.state.answers[this.qid];
    if (!ans.selected?.length && !(ans.text ?? "").trim()) {
      this.setStatus("Выберите вариант или напишите ответ.", true);
      cx.notify();
      return;
    }
    ans.confirmed = true;
    this.dirty.add(this.qid);
    const cur = openRound(this.state);
    const nextUnconfirmed = cur?.questions.find((q) => q.id !== this.qid && !this.state.answers[q.id]?.confirmed);
    cx.spawn(async (cx) => {
      try {
        await this.flush();
        this.setStatus("Ответ подтверждён.", false);
        if (nextUnconfirmed) {
          this.qid = nextUnconfirmed.id;
          this.optIndex = 0;
          const nextFound = locateQuestion(this.state, this.qid);
          this.navZone = (nextFound?.q?.options?.length ?? 0) > 0 ? "options" : "list";
          this.loadEditorsFromState();
          if (this.focusedInput === "answer") {
            this.answerInput.blur();
            this.handle.focus();
          }
        }
        this.updateStatus();
      } catch (e) {
        this.setStatus(`Не удалось сохранить подтверждение: ${e?.message ?? e}`, true);
      }
      cx.notify();
    });
    cx.notify();
  }

  submitRound(cx) {
    if (!this.client || !this.state || this.busy) return;
    this.busy = true;
    cx.spawn(async (cx) => {
      try {
        await this.flush();
        const res = await this.client.request("/api/submit", {});
        this.qid = null;
        this.reopenEditing = false;
        this.applyNotify(res.notify, true);
        const latest = await this.client.request("/api/state");
        this.mergeState(latest);
        this.updateStatus();
      } catch (e) {
        this.setStatus(`Отправка не выполнена: ${e?.message ?? e}`, true);
      } finally {
        this.busy = false;
        cx.notify();
      }
    });
    cx.notify();
  }

  saveReopen(cx) {
    if (!this.client || !this.qid) return;
    const reason = this.reopenInput.value().trim();
    if (!reason) {
      this.setStatus("Напишите причину пересмотра.", true);
      cx.notify();
      return;
    }
    const qid = this.qid;
    cx.spawn(async (cx) => {
      try {
        await this.client.request("/api/reopen", { question_id: qid, reason });
        this.state.reopen[qid] = reason;
        this.reopenEditing = false;
        this.setStatus(
          openRound(this.state)
            ? "Запрос на пересмотр уйдёт со следующей отправкой."
            : "Нажмите «Отправить пересмотр», чтобы агент получил запрос.",
          false,
        );
      } catch (e) {
        this.setStatus(`Запрос не сохранён: ${e?.message ?? e}`, true);
      }
      cx.notify();
    });
  }

  cancelReopen(cx) {
    if (this.reopenEditing) {
      this.reopenEditing = false;
      cx.notify();
      return;
    }
    if (!this.client || !this.qid) return;
    const qid = this.qid;
    cx.spawn(async (cx) => {
      try {
        await this.client.request("/api/reopen", { question_id: qid, reason: null });
        delete this.state.reopen[qid];
        this.setStatus("Запрос на пересмотр отменён.", false);
      } catch (e) {
        this.setStatus(`Ошибка отмены: ${e?.message ?? e}`, true);
      }
      cx.notify();
    });
  }

  // --- Discussion chat & agent picker ----------------------------------------

  sendChat(summarize, cx) {
    if (!this.client || !this.qid || this.state?.finished) return;
    const qid = this.qid;
    const text = summarize ? "summary" : this.messageInput.value();
    if (!summarize && !text.trim()) {
      this.setStatus("Напишите сообщение для обсуждения.", true);
      cx.notify();
      return;
    }
    cx.spawn(async (cx) => {
      try {
        await this.flush();
        await this.client.request("/api/chat", { question_id: qid, message: text, summarize });
        if (!summarize) {
          this.syncingEditor = true;
          this.messageInput.set_value("");
          this.syncingEditor = false;
          if (this.state.branches[qid]) this.state.branches[qid].input_draft = "";
          this.draftDirty.delete(qid);
        }
        const latest = await this.client.request("/api/state");
        this.mergeState(latest);
      } catch (e) {
        this.setStatus(`Действие не подтверждено: ${e?.message ?? e}`, true);
      }
      cx.notify();
    });
  }

  stopChat(cx) {
    if (!this.client || !this.qid) return;
    const qid = this.qid;
    cx.spawn(async (cx) => {
      try {
        await this.client.request("/api/stop", { question_id: qid });
      } catch (e) {
        this.setStatus(`Не удалось остановить: ${e?.message ?? e}`, true);
      }
      cx.notify();
    });
  }

  insertSummary(cx) {
    if (!this.qid || !this.isOpen(this.qid)) return;
    const summary = this.state.branches?.[this.qid]?.summary;
    if (!summary) return;
    const cur = this.answerInput.value().trimEnd();
    const next = cur ? `${cur}\n\n${summary}` : summary;
    this.syncingEditor = true;
    this.answerInput.set_value(next);
    this.syncingEditor = false;
    this.state.answers[this.qid].text = next;
    this.state.answers[this.qid].confirmed = false;
    this.dirty.add(this.qid);
    this.expandedChat = false;
    this.answerInput.focus();
    cx.spawn(async (cx) => {
      try { await this.flush(); } catch {}
      cx.notify();
    });
    cx.notify();
  }

  applyRuntime(nextRuntime, restart, cx) {
    if (!this.client || !this.state) return;
    const payload = { runtime: nextRuntime, restart: Boolean(restart) };
    if (restart && this.qid) payload.question_id = this.qid;
    cx.spawn(async (cx) => {
      try {
        await this.client.request("/api/runtime", payload);
        const latest = await this.client.request("/api/state");
        this.mergeState(latest);
        this.customModelOpen = false;
        this.setStatus(restart ? "Чат перезапущен с новым агентом." : "Агент для новых чатов обновлён.", false);
      } catch (e) {
        this.setStatus(`Не удалось сменить агента: ${e?.message ?? e}`, true);
      }
      cx.notify();
    });
  }

  pickHarness(hid, cx) {
    const info = this.catalog.harnesses?.[hid];
    const models = info?.models ?? [];
    const cur = this.state.runtime;
    const model = models[0]?.id ?? cur.model;
    const efforts = models[0]?.efforts ?? info?.efforts ?? ["medium"];
    const effort = efforts.includes(cur.effort) ? cur.effort : (efforts[0] ?? "medium");
    this.applyRuntime({ harness: hid, model, effort }, false, cx);
  }

  pickModel(modelId, cx) {
    const rt = this.state.runtime;
    const info = this.catalog.harnesses?.[rt.harness];
    const entry = (info?.models ?? []).find((m) => m.id === modelId);
    const efforts = entry?.efforts ?? info?.efforts ?? [rt.effort];
    const effort = efforts.includes(rt.effort) ? rt.effort : (efforts[0] ?? rt.effort);
    this.applyRuntime({ harness: rt.harness, model: modelId, effort }, false, cx);
  }

  pickEffort(effort, cx) {
    const rt = this.state.runtime;
    this.applyRuntime({ harness: rt.harness, model: rt.model, effort }, false, cx);
  }

  applyCustomModel(cx) {
    const model = this.customModelInput.value().trim();
    if (!model) return;
    const rt = this.state.runtime;
    this.applyRuntime({ harness: rt.harness, model, effort: rt.effort }, false, cx);
  }

  // --- Keyboard navigation ---------------------------------------------------

  onKeyDown(e, cx) {
    const k = (e.key || "").toLowerCase();
    const ctrl = Boolean(e.modifiers?.control);
    const shift = Boolean(e.modifiers?.shift);
    const ks = (e.keystroke || "").toLowerCase();

    // Support Ctrl+Shift+V paste in all text fields (familiar terminal shortcut).
    if ((ks === "ctrl-shift-v" || (ctrl && shift && k === "v")) && this.focusedInput) {
      this.pasteClipboard(cx);
      cx.stop_propagation();
      return;
    }

    // Global function keys and Ctrl+S work from anywhere, including text inputs.
    if (k === "f2") { this.showList = !this.showList; cx.notify(); cx.stop_propagation(); return; }
    if (k === "f7") { this.showChat = !this.showChat; if (!this.showChat) this.expandedChat = false; cx.notify(); cx.stop_propagation(); return; }
    if (k === "f3") { this.expandedChat = !this.expandedChat; if (this.expandedChat) this.showChat = true; cx.notify(); cx.stop_propagation(); return; }
    if (k === "f4" && this.qid && this.isOpen(this.qid)) { this.answerInput.focus(); cx.stop_propagation(); return; }
    if (k === "f6" && this.qid && !this.state?.finished) { this.showChat = true; this.messageInput.focus(); cx.stop_propagation(); return; }
    if (ks === "ctrl-s" || (ctrl && !shift && k === "s")) { this.confirmCurrent(cx); cx.stop_propagation(); return; }

    // While typing inside a text field, Esc returns keyboard focus to navigation;
    // all other keys stay with the text editor.
    if (this.focusedInput) {
      if (k === "escape") {
        this.activeInputState()?.blur();
        this.handle.focus();
        cx.notify();
        cx.stop_propagation();
      }
      return;
    }

    const found = locateQuestion(this.state, this.qid);
    const opts = found?.q?.options ?? [];
    const live = Boolean(this.qid && this.isOpen(this.qid) && !this.state?.finished);

    if (k === "left") {
      this.showList = true;
      this.navZone = "list";
      cx.notify();
      cx.stop_propagation();
      return;
    }
    if (k === "right") {
      if (opts.length > 0 && live) {
        this.navZone = "options";
        this.optIndex = Math.max(0, Math.min(opts.length - 1, this.optIndex));
        cx.notify();
      } else if (live) {
        this.answerInput.focus();
      }
      cx.stop_propagation();
      return;
    }

    if (this.navZone === "options" && opts.length > 0 && live) {
      if (k === "up") {
        this.optIndex = (this.optIndex - 1 + opts.length) % opts.length;
        cx.notify();
        cx.stop_propagation();
        return;
      }
      if (k === "down") {
        this.optIndex = (this.optIndex + 1) % opts.length;
        cx.notify();
        cx.stop_propagation();
        return;
      }
      if (k === "space" || k === " ") {
        const opt = opts[this.optIndex];
        if (opt) this.toggleOption(opt.id, cx);
        cx.stop_propagation();
        return;
      }
      if (k === "enter") {
        const ans = this.state.answers[this.qid];
        if (!ans?.selected?.length && !(ans?.text ?? "").trim()) {
          const opt = opts[this.optIndex];
          if (opt) this.toggleOption(opt.id, cx);
        } else {
          this.confirmCurrent(cx);
        }
        cx.stop_propagation();
        return;
      }
    }

    // List zone (or text-only / submitted question): up/down switches questions.
    if (k === "up") { this.stepQuestion(-1, cx); cx.stop_propagation(); return; }
    if (k === "down") { this.stepQuestion(1, cx); cx.stop_propagation(); return; }
    if (k === "enter" && this.navZone === "list" && live) {
      if (opts.length > 0) {
        this.navZone = "options";
        this.optIndex = 0;
        cx.notify();
      } else {
        this.answerInput.focus();
      }
      cx.stop_propagation();
    }
  }

  // --- Rendering helpers -----------------------------------------------------

  btn(id, label, onClick, t, { primary = false, danger = false, disabled = false, active = false } = {}) {
    const bg = disabled ? t.surface
      : primary ? t.solid
      : danger ? t.raised
      : active ? t.selected
      : t.raised;
    const fg = disabled ? t.dim
      : primary ? t.solid_foreground
      : danger ? (t.ansi1 || t.blocked)
      : active ? t.accent
      : t.foreground;
    const border = primary ? t.solid : active ? t.accent : t.border;
    return h_flex()
      .id(id)
      .h(28).px(11).items_center().justify_center().rounded(6)
      .border_1().border_color(border).bg(bg)
      .text_color(fg).text_size(12).font_medium()
      .when(!disabled, (el) => el.cursor_pointer().hover((s) => s.opacity(0.86)).on_click((_e, cx) => onClick(cx)))
      .child(label);
  }

  pill(id, label, selected, onClick, t) {
    return h_flex()
      .id(id)
      .h(22).px(8).items_center().rounded(5)
      .border_1().border_color(selected ? t.accent : t.border)
      .bg(selected ? t.selected : t.surface)
      .text_color(selected ? t.accent : t.muted).text_size(11).font_medium()
      .cursor_pointer().hover((s) => s.bg(t.hover))
      .on_click((_e, cx) => onClick(cx))
      .child(label);
  }

  renderHeader(t) {
    const cur = openRound(this.state);
    const title = this.state?.rounds?.length ? this.state.rounds[this.state.rounds.length - 1].title : "Загрузка…";
    const total = cur ? cur.questions.length : 0;
    const confirmed = cur ? cur.questions.filter((q) => this.state.answers[q.id]?.confirmed).length : 0;
    const runningInRound = cur ? cur.questions.some((q) => this.state.branches[q.id]?.status === "running") : false;
    const reopenCount = Object.keys(this.state?.reopen ?? {}).length;
    const canSubmitRound = Boolean(cur && confirmed === total && total > 0 && !runningInRound && !this.state.finished && !this.busy);
    const canSubmitReopen = Boolean(!cur && reopenCount > 0 && !this.state.finished && !this.busy);
    const submitLabel = cur
      ? `Отправить все ответы${reopenCount ? ` (+${reopenCount} ↺)` : ""}`
      : `Отправить пересмотр (${reopenCount})`;

    const branch = this.qid ? this.state?.branches?.[this.qid] : null;
    const msgCount = branch?.messages?.length ?? 0;
    const chatRunning = branch?.status === "running";
    const chatBtnLabel = chatRunning ? "Чат…" : msgCount > 0 ? `Чат (${msgCount})` : "Обсудить";

    const listShown = this.showList && !(this.showChat && this.size.width < 980);

    return h_flex()
      .w_full().h(42).px(10).gap(8).items_center().justify_between()
      .bg(t.chrome).border_b_1().border_color(t.border)
      .child(
        h_flex().gap(7).items_center().min_w(0).flex_1()
          .child(
            h_flex()
              .id("tog-list")
              .w(26).h(26).items_center().justify_center().rounded(5)
              .when(listShown, (el) => el.bg(t.surface))
              .text_color(listShown ? t.foreground : t.dim).text_size(13)
              .cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground))
              .on_click((_e, cx) => {
                this.showList = !this.showList;
                if (this.showList && this.size.width < 760) this.showChat = false;
                cx.notify();
              })
              .child("◧")
          )
          .child(div().text_size(13).font_semibold().text_color(t.accent).child("Grill"))
          .child(div().text_size(12).text_color(t.dim).child("·"))
          .child(div().text_size(13).font_medium().text_color(t.foreground).truncate().child(title))
          .when(Boolean(cur), (el) =>
            el.child(
              div().px(6).py(2).rounded(5).bg(t.surface).border_1().border_color(t.border)
                .text_size(11).text_color(confirmed === total ? (t.done || t.ansi2) : t.muted)
                .child(`${confirmed}/${total}`)
            )
          )
      )
      .child(
        h_flex().gap(6).items_center()
          .when(Boolean(this.qid), (el) =>
            el.child(this.btn("tog-chat", chatBtnLabel, (cx) => {
              this.showChat = !this.showChat;
              if (!this.showChat) this.expandedChat = false;
              cx.notify();
            }, t, { active: this.showChat }))
          )
          .when(Boolean(cur || reopenCount > 0) && !this.state?.finished, (el) =>
            el.child(this.btn("submit-all", submitLabel, (cx) => this.submitRound(cx), t, {
              primary: canSubmitRound || canSubmitReopen,
              disabled: !(canSubmitRound || canSubmitReopen),
            }))
          )
      );
  }

  renderList(t) {
    const numbers = this.state.numbers || {};
    const sent = new Set(this.state.submitted_rounds || []);
    const reopen = this.state.reopen || {};
    const cur = openRound(this.state);
    const waiting = !cur && !this.state.finished;

    const rows = [];
    this.state.rounds.forEach((doc, idx) => {
      const n = idx + 1;
      const isSent = sent.has(doc.id);
      const unfolded = this.unfolded.has(n);
      const foldedReopen = !unfolded && doc.questions.some((q) => Boolean(reopen[q.id]));

      rows.push(
        h_flex()
          .id(`round-hdr-${n}`)
          .w_full().px(10).py(6).mt(idx > 0 ? 6 : 0).gap(6).items_center().justify_between()
          .rounded(6).cursor_pointer().hover((s) => s.bg(t.hover))
          .on_click((_e, cx) => {
            if (this.unfolded.has(n)) this.unfolded.delete(n);
            else {
              this.unfolded.add(n);
              if (doc.questions.length) this.selectQuestion(doc.questions[0].id, cx);
            }
            cx.notify();
          })
          .child(
            h_flex().gap(5).items_center()
              .child(div().text_size(11).text_color(t.dim).child(unfolded ? "▾" : "▸"))
              .child(div().text_size(12).font_semibold().text_color(t.foreground).child(`Раунд ${n}`))
              .child(div().text_size(11).text_color(isSent ? t.dim : t.accent).child(isSent ? "отправлен" : "текущий"))
          )
          .when(foldedReopen, (el) => el.child(div().text_size(12).text_color(t.ansi3 || t.working).child("↺")))
      );

      if (!unfolded) return;
      for (const q of doc.questions) {
        const ans = this.state.answers[q.id] || {};
        const hasReopen = Boolean(reopen[q.id]);
        const hasDraft = Boolean(ans.selected?.length || (ans.text ?? "").trim());
        const mark = hasReopen ? "↺" : ans.confirmed ? "✓" : hasDraft ? "◐" : "○";
        const markColor = hasReopen ? (t.ansi3 || t.working)
          : ans.confirmed ? (t.done || t.ansi2)
          : hasDraft ? (t.ansi3 || t.working)
          : t.dim;
        const selected = this.qid === q.id;
        const chatRunning = this.state.branches?.[q.id]?.status === "running";

        rows.push(
          h_flex()
            .id(`q-row-${q.id}`)
            .w_full().px(10).py(7).gap(7).items_start().rounded(6)
            .when(selected, (el) => el.bg(t.selected))
            .when(selected && this.navZone === "list" && !this.focusedInput, (el) => el.border_l_2().border_color(t.accent))
            .cursor_pointer().hover((s) => s.bg(selected ? t.selected : t.hover))
            .on_click((_e, cx) => {
              this.navZone = "list";
              this.activeInputState()?.blur();
              this.handle.focus();
              this.selectQuestion(q.id, cx, { keepZone: true });
            })
            .child(div().w(14).text_size(12).font_semibold().text_color(markColor).child(mark))
            .child(
              div().flex_1().min_w(0).text_size(12.5)
                .text_color(selected ? t.foreground : t.muted)
                .child(`${numbers[q.id] ?? "?"}. ${q.title}`)
            )
            .when(chatRunning, (el) =>
              el.child(div().text_size(11).text_color(t.accent).frames(SPINNER_FRAMES, 90))
            )
        );
      }
    });

    if (waiting) {
      rows.push(
        h_flex()
          .id("waiting-row")
          .w_full().mt(8).px(10).py(7).gap(7).items_center().rounded(6)
          .bg(this.qid === null ? t.selected : t.surface)
          .border_1().border_color(t.border)
          .cursor_pointer().hover((s) => s.bg(t.hover))
          .on_click((_e, cx) => { this.qid = null; cx.notify(); })
          .child(div().text_size(11).text_color(t.accent).frames(SPINNER_FRAMES, 110))
          .child(div().text_size(12).text_color(t.muted).child("Агент готовит раунд"))
      );
    }

    return v_flex()
      .size_full().min_h(0).bg(t.chrome).border_r_1().border_color(t.border)
      .child(
        v_flex()
          .id("list-scroll")
          .flex_1().min_h(0).p(8).gap(2).overflow_y_scrollbar().track_scroll(this.listScroll)
          .children(rows)
      );
  }

  renderWaitingCenter(t) {
    const info = this.state.notify;
    const isErr = info?.status === "failed";
    const isPending = info?.status === "pending";
    const heading = this.state.finished
      ? "Grill завершён"
      : "Ожидание следующего раунда";
    const body = this.state.finished
      ? FINISHED_TEXT
      : (this.submitNotice || WAITING_TEXT);

    return v_flex()
      .flex_1().min_w(0).h_full().p(24).items_center().justify_center().bg(t.background)
      .child(
        v_flex()
          .w(520).max_w_full().p(20).gap(10).rounded(10)
          .bg(t.surface).border_1().border_color(isErr ? (t.ansi1 || t.blocked) : t.border)
          .child(
            h_flex().gap(8).items_center()
              .when(isPending, (el) => el.child(div().text_size(14).text_color(t.accent).frames(SPINNER_FRAMES, 90)))
              .child(div().text_size(15).font_semibold().text_color(t.foreground).child(heading))
          )
          .child(div().text_size(13).text_color(isErr ? (t.ansi1 || t.blocked) : t.muted).child(body))
          .child(
            div().pt(6).text_size(12).text_color(t.dim)
              .child("Выберите любой отправленный вопрос в списке слева, чтобы посмотреть ответ, продолжить обсуждение или запросить пересмотр.")
          )
      );
  }

  renderQuestionCenter(t) {
    const found = locateQuestion(this.state, this.qid);
    if (!found) return this.renderWaitingCenter(t);
    const { roundIndex, q } = found;
    const live = this.isOpen(q.id) && !this.state.finished;
    const ans = this.state.answers[q.id] || { selected: [], text: "", confirmed: false };
    const mode = q.mode || "single";
    const recommended = new Set(q.recommended || []);
    const pendingReopen = this.state.reopen?.[q.id] ?? null;
    const num = this.state.numbers?.[q.id] ?? "?";
    const amber = t.ansi3 || t.working;

    const optionCards = (q.options || []).map((opt, idx) => {
      const chosen = (ans.selected || []).includes(opt.id);
      const isRec = recommended.has(opt.id);
      const kbdFocused = live && this.navZone === "options" && !this.focusedInput && idx === this.optIndex;
      const glyph = mode === "multiple" ? (chosen ? "☑" : "☐") : (chosen ? "●" : "○");
      const borderCol = kbdFocused ? t.accent : chosen ? t.accent : isRec ? amber : t.border;
      return h_flex()
        .id(`opt-${q.id}-${opt.id}`)
        .w_full().p(10).gap(10).items_start().rounded(8)
        .border_1().border_color(borderCol)
        .when(kbdFocused, (el) => el.border_l_2().border_color(t.accent))
        .bg(chosen ? t.selected : kbdFocused ? t.hover : t.surface)
        .when(live, (el) => el.cursor_pointer().hover((s) => s.bg(chosen ? t.selected : t.hover)).on_click((_e, cx) => {
          this.optIndex = idx;
          this.navZone = "options";
          this.activeInputState()?.blur();
          this.handle.focus();
          this.toggleOption(opt.id, cx);
        }))
        .child(div().pt(1).text_size(13).text_color(chosen ? t.accent : t.dim).child(glyph))
        .child(
          v_flex().flex_1().min_w(0).gap(3)
            .child(
              h_flex().gap(8).items_center().justify_between()
                .child(div().flex_1().text_size(13).font_medium().text_color(t.foreground).child(opt.label))
                .when(isRec, (el) =>
                  el.child(
                    div().px(6).py(1).rounded(4).border_1().border_color(amber)
                      .text_size(10.5).text_color(amber).child("совет агента")
                  )
                )
            )
            .when(Boolean(opt.description), (el) =>
              el.child(div().text_size(12).text_color(t.muted).child(opt.description))
            )
        );
    });

    return v_flex()
      .flex_1().min_w(0).h_full().bg(t.background)
      .child(
        v_flex()
          .id("center-scroll")
          .flex_1().min_h(0).p(20).gap(14).overflow_y_scrollbar().track_scroll(this.centerScroll)
          // Question metadata line
          .child(
            h_flex().gap(8).items_center()
              .child(div().text_size(11.5).font_semibold().text_color(t.accent).child(`Вопрос ${num}`))
              .child(div().text_size(11.5).text_color(t.dim).child(`· Раунд ${roundIndex} · ${MODES[mode] || mode}`))
              .when(!live, (el) =>
                el.child(div().px(6).py(1).rounded(4).bg(t.surface).border_1().border_color(t.border).text_size(10.5).text_color(t.dim).child("Отправлен · только чтение"))
              )
              .when(live && ans.confirmed, (el) =>
                el.child(div().px(6).py(1).rounded(4).bg(t.surface).border_1().border_color(t.done || t.ansi2).text_size(10.5).text_color(t.done || t.ansi2).child("✓ Подтверждён"))
              )
          )
          // Title & body
          .child(div().text_size(17).font_semibold().text_color(t.foreground).child(q.title))
          .child(
            div().w_full().text_size(13).text_color(t.foreground)
              .child(TextView.markdown(`q-body-${q.id}`, q.body).selectable(true).raw_html(false))
          )
          // Agent recommendation callout
          .child(
            v_flex().w_full().p(12).gap(4).rounded(8).bg(t.surface)
              .border_1().border_color(t.border).border_l_2().border_color(amber)
              .child(div().text_size(11).font_semibold().text_color(amber).child("Рекомендация агента"))
              .child(
                div().w_full().text_size(12.5).text_color(t.muted)
                  .child(TextView.markdown(`q-rec-${q.id}`, q.recommendation).selectable(true).raw_html(false))
              )
          )
          // Options
          .when(optionCards.length > 0, (el) =>
            el.child(v_flex().w_full().gap(6).children(optionCards))
          )
          // Answer area (editable when live, read-only summary when sent)
          .when(live, (el) =>
            el.child(
              v_flex().w_full().gap(6)
                .child(div().text_size(11.5).text_color(t.dim).child("Свободный ответ или оговорки (Ctrl+Enter — подтвердить)"))
                .child(
                  div().w_full().p(8).rounded(8).bg(t.surface).border_1().border_color(t.input || t.border)
                    .child(Textarea.new(this.answerInput).w_full().text_size(13).text_color(t.foreground))
                )
                .child(
                  h_flex().pt(4).gap(8).items_center().justify_end()
                    .child(this.btn("confirm-btn", ans.confirmed ? "✓ Подтверждено" : "Подтвердить ответ", (cx) => this.confirmCurrent(cx), t, { primary: !ans.confirmed }))
                )
            )
          )
          .when(!live, (el) =>
            el.child(
              v_flex().w_full().gap(8)
                .when(Boolean((ans.text ?? "").trim()), (inner) =>
                  inner.child(
                    v_flex().w_full().p(10).gap(4).rounded(8).bg(t.surface).border_1().border_color(t.border)
                      .child(div().text_size(11).text_color(t.dim).child("Ваш текст ответа"))
                      .child(div().text_size(13).text_color(t.foreground).child(ans.text))
                  )
                )
                // Reopen controls for submitted questions (before finish)
                .when(!this.state.finished, (inner) =>
                  inner.child(
                    v_flex().w_full().gap(8)
                      .when(!pendingReopen && !this.reopenEditing, (r) =>
                        r.child(
                          h_flex().child(
                            this.btn("reopen-start", "↺ Пересмотреть ответ", (cx) => {
                              this.reopenEditing = true;
                              this.reopenInput.set_value("");
                              cx.notify();
                              this.reopenInput.focus();
                            }, t)
                          )
                        )
                      )
                      .when(this.reopenEditing, (r) =>
                        r.child(
                          v_flex().w_full().p(10).gap(8).rounded(8).bg(t.surface).border_1().border_color(amber)
                            .child(div().text_size(11.5).font_semibold().text_color(amber).child("Причина пересмотра"))
                            .child(Textarea.new(this.reopenInput).w_full().text_size(12.5).text_color(t.foreground))
                            .child(
                              h_flex().gap(8)
                                .child(this.btn("reopen-save", "Попросить пересмотр", (cx) => this.saveReopen(cx), t, { primary: true }))
                                .child(this.btn("reopen-cancel", "Отмена", (cx) => this.cancelReopen(cx), t))
                            )
                        )
                      )
                      .when(Boolean(pendingReopen) && !this.reopenEditing, (r) =>
                        r.child(
                          v_flex().w_full().p(10).gap(6).rounded(8).bg(t.surface).border_1().border_color(amber)
                            .child(div().text_size(11.5).font_semibold().text_color(amber).child("↺ Запрошен пересмотр"))
                            .child(div().text_size(12.5).text_color(t.foreground).child(pendingReopen))
                            .child(div().text_size(11).text_color(t.dim).child("Уйдёт агенту со следующей отправкой."))
                            .child(h_flex().pt(2).child(this.btn("reopen-drop", "Отменить пересмотр", (cx) => this.cancelReopen(cx), t)))
                        )
                      )
                  )
                )
            )
          )
      );
  }

  renderAgentPicker(branch, t) {
    const rt = this.state.runtime || {};
    const harnesses = this.catalog.harnesses || {};
    const hIds = Object.keys(harnesses).length ? Object.keys(harnesses) : ["codex", "claude"];
    const hInfo = harnesses[rt.harness] || {};
    const models = hInfo.models || [];
    const currentModelObj = models.find((m) => m.id === rt.model);
    const efforts = currentModelObj?.efforts || hInfo.efforts || ["low", "medium", "high"];
    const startedDiff = Boolean(branch?.thread_id && branch?.runtime && (
      branch.runtime.harness !== rt.harness || branch.runtime.model !== rt.model || branch.runtime.effort !== rt.effort
    ));

    return v_flex()
      .w_full().p(10).gap(8).bg(t.surface).border_b_1().border_color(t.border)
      .child(
        h_flex().gap(6).items_center().flex_wrap()
          .child(div().text_size(11).text_color(t.dim).child("CLI:"))
          .children(hIds.map((hid) =>
            this.pill(`h-${hid}`, harnesses[hid]?.label || hid, rt.harness === hid, (cx) => this.pickHarness(hid, cx), t)
          ))
      )
      .when(models.length > 0, (el) =>
        el.child(
          h_flex().gap(5).items_center().flex_wrap()
            .child(div().text_size(11).text_color(t.dim).child("Модель:"))
            .children(models.slice(0, 6).map((m) =>
              this.pill(`m-${m.id}`, m.label || m.id, rt.model === m.id, (cx) => this.pickModel(m.id, cx), t)
            ))
            .child(this.pill("m-custom", "Другая…", this.customModelOpen, (cx) => {
              this.customModelOpen = !this.customModelOpen;
              if (this.customModelOpen) {
                this.customModelInput.set_value(rt.model || "");
                this.customModelInput.focus();
              }
              cx.notify();
            }, t))
        )
      )
      .when(this.customModelOpen, (el) =>
        el.child(
          h_flex().gap(6).items_center()
            .child(
              Input.new(this.customModelInput).flex_1().h(28).px(8).rounded(6)
                .border_1().border_color(t.accent).bg(t.background).text_size(12).text_color(t.foreground)
            )
            .child(this.btn("m-apply", "OK", (cx) => this.applyCustomModel(cx), t, { primary: true }))
        )
      )
      .child(
        h_flex().gap(5).items_center().flex_wrap()
          .child(div().text_size(11).text_color(t.dim).child("Effort:"))
          .children(efforts.map((ef) =>
            this.pill(`ef-${ef}`, ef, rt.effort === ef, (cx) => this.pickEffort(ef, cx), t)
          ))
      )
      .when(Boolean(branch?.thread_id), (el) =>
        el.child(
          h_flex().pt(2).gap(8).items_center().justify_between()
            .child(div().text_size(11).text_color(t.dim).child(`Текущий чат: ${runtimeLabel(branch.runtime)}`))
            .when(startedDiff || branch?.messages?.length > 0, (r) =>
              r.child(this.btn("chat-restart", "Новый чат", (cx) => this.applyRuntime(rt, true, cx), t, { disabled: branch.status === "running" }))
            )
        )
      );
  }

  renderChat(t) {
    if (!this.qid) {
      return v_flex()
        .w(this.expandedChat ? undefined : 380).when(this.expandedChat, (el) => el.flex_1())
        .h_full().bg(t.chrome).border_l_1().border_color(t.border)
        .p(20).items_center().justify_center()
        .child(div().text_size(12.5).text_color(t.dim).child("Выберите вопрос, чтобы открыть его отдельное обсуждение."));
    }

    const branch = this.state.branches?.[this.qid] || { messages: [], status: "idle", error: null, summary: "", partial: "" };
    const running = branch.status === "running";
    const finished = Boolean(this.state.finished);
    const activeRuntime = branch.thread_id && branch.runtime ? branch.runtime : this.state.runtime;
    const canInsert = Boolean(branch.summary && this.isOpen(this.qid) && !finished);

    const bubbles = [];
    if (!branch.messages.length && !branch.partial && !running) {
      bubbles.push(
        div().p(12).rounded(8).bg(t.surface).border_1().border_color(t.border)
          .text_size(12).text_color(t.dim)
          .child("Отдельный чат по этому вопросу. Переписка не попадает к основному агенту; только ваш подтверждённый ответ.")
      );
    }

    branch.messages.forEach((msg, idx) => {
      const isUser = msg.role === "user";
      bubbles.push(
        v_flex()
          .id(`msg-${this.qid}-${idx}`)
          .w_full().p(10).gap(4).rounded(8)
          .bg(isUser ? t.raised : t.surface)
          .border_1().border_color(isUser ? t.border : t.border)
          .child(
            div().text_size(10.5).font_semibold().text_color(isUser ? t.accent : t.muted)
              .child(isUser ? "Вы" : runtimeLabel(activeRuntime))
          )
          .child(
            div().w_full().text_size(12.5).text_color(t.foreground)
              .child(TextView.markdown(`chat-md-${this.qid}-${idx}`, msg.text).selectable(true).raw_html(false))
          )
      );
    });

    if (branch.partial) {
      bubbles.push(
        v_flex()
          .id(`msg-partial-${this.qid}`)
          .w_full().p(10).gap(4).rounded(8).bg(t.surface).border_1().border_color(t.accent)
          .child(div().text_size(10.5).font_semibold().text_color(t.accent).child(`${runtimeLabel(activeRuntime)} · печатает…`))
          .child(
            div().w_full().text_size(12.5).text_color(t.foreground)
              .child(TextView.markdown(`chat-partial-${this.qid}`, branch.partial).selectable(true).raw_html(false))
          )
      );
    }

    if (running) {
      bubbles.push(
        h_flex().px(6).py(4).gap(8).items_center()
          .child(div().text_size(12).text_color(t.accent).frames(SPINNER_FRAMES, 90))
          .child(div().text_size(11.5).text_color(t.muted).child(`${branch.activity || "думает"} · ${formatElapsed(branch.started_at)}`))
      );
    }

    if (branch.error) {
      bubbles.push(
        div().w_full().p(10).rounded(8).bg(t.surface).border_1().border_color(t.ansi1 || t.blocked)
          .text_size(12).text_color(t.ansi1 || t.blocked).child(branch.error)
      );
    }

    const fullChat = this.expandedChat || this.size.width < 760;

    return v_flex()
      .size_full().min_h(0).bg(t.chrome).when(!fullChat, (el) => el.border_l_1().border_color(t.border))
      // Chat panel header with back/close and agent selector toggle
      .child(
        h_flex().w_full().h(36).px(10).gap(6).items_center().justify_between().border_b_1().border_color(t.border)
          .child(
            h_flex().gap(6).items_center()
              .child(this.btn("chat-close", fullChat ? "← К вопросу" : "✕", (cx) => {
                this.showChat = false;
                this.expandedChat = false;
                cx.notify();
              }, t))
              .child(div().text_size(12).font_semibold().text_color(t.foreground).child("Обсуждение"))
          )
          .child(
            h_flex().gap(5).items_center()
              .when(this.size.width >= 760, (el) =>
                el.child(this.pill("chat-expand", this.expandedChat ? "Узкий" : "Шире", this.expandedChat, (cx) => {
                  this.expandedChat = !this.expandedChat;
                  cx.notify();
                }, t))
              )
              .child(
                this.pill("agent-tog", runtimeLabel(this.state.runtime), this.showAgentPicker, (cx) => {
                  this.showAgentPicker = !this.showAgentPicker;
                  cx.notify();
                }, t)
              )
          )
      )
      .when(this.showAgentPicker && !finished, (el) => el.child(this.renderAgentPicker(branch, t)))
      // Message stream
      .child(
        v_flex()
          .id("chat-scroll")
          .flex_1().min_h(0).p(12).gap(8).overflow_y_scrollbar().track_scroll(this.chatScroll)
          .children(bubbles)
      )
      // Insert draft banner when summary exists
      .when(canInsert, (el) =>
        el.child(
          h_flex().w_full().px(12).py(8).gap(8).items_center().justify_between()
            .bg(t.surface).border_t_1().border_color(t.border)
            .child(div().text_size(11.5).text_color(t.done || t.ansi2).child("Готов черновик ответа"))
            .child(this.btn("insert-summary", "Вставить в ответ", (cx) => this.insertSummary(cx), t, { primary: true }))
        )
      )
      // Composer
      .when(!finished, (el) =>
        el.child(
          v_flex().w_full().p(10).gap(8).border_t_1().border_color(t.border).bg(t.surface)
            .child(
              div().w_full().p(6).rounded(6).bg(t.background).border_1().border_color(t.input || t.border)
                .child(Textarea.new(this.messageInput).w_full().text_size(12.5).text_color(t.foreground))
            )
            .child(
              h_flex().gap(6).items_center().justify_between()
                .child(
                  h_flex().gap(6)
                    .child(this.btn("chat-send", "Отправить", (cx) => this.sendChat(false, cx), t, { primary: true, disabled: running }))
                    .child(this.btn("chat-sum", "Черновик", (cx) => this.sendChat(true, cx), t, { disabled: running || !branch.messages.length }))
                )
                .when(running, (r) =>
                  r.child(this.btn("chat-stop", "Остановить", (cx) => this.stopChat(cx), t, { danger: true }))
                )
            )
        )
      );
  }

  renderFooter(t) {
    return h_flex()
      .w_full().h(26).px(14).items_center().justify_between()
      .bg(t.chrome).border_t_1().border_color(t.border)
      .child(
        div().flex_1().min_w(0).truncate().text_size(11.5)
          .text_color(this.statusError ? (t.ansi1 || t.blocked) : t.muted)
          .child(this.statusText || "")
      )
      .when(this.size.width >= 760, (el) =>
        el.child(
          div().pl(12).text_size(11).text_color(t.dim)
            .child("←/→ список/варианты · ↑/↓ выбор · Space отметить · Enter подтвердить · F7 чат")
        )
      );
  }

  render(cx) {
    const t = theme();
    // Restart polling if the window became visible again after being hidden.
    if (this.pollPaused && win()?.visible !== false && !checking()) {
      this.pollPaused = false;
      this.tick(cx);
    }

    if (this.loading) {
      return v_flex().size_full().bg(t.background).items_center().justify_center().gap(8)
        .child(div().text_size(15).text_color(t.accent).frames(SPINNER_FRAMES, 90))
        .child(div().text_size(13).text_color(t.muted).child("Подключение к Grill…"));
    }

    if (this.error || !this.state) {
      return v_flex().size_full().bg(t.background).items_center().justify_center().p(24).gap(10)
        .child(div().text_size(15).font_semibold().text_color(t.ansi1 || t.blocked).child("Grill недоступен"))
        .child(div().text_size(13).text_color(t.muted).child(this.error || "Нет данных сессии."))
        .when(Boolean(this.client), (el) =>
          el.child(this.btn("retry-boot", "Повторить", (cx) => { this.loading = true; this.error = null; this.boot(cx); cx.notify(); }, t, { primary: true }))
        );
    }

    const fullChat = this.showChat && (this.expandedChat || this.size.width < 760);
    const listVisible = this.showList && !fullChat && !(this.showChat && this.size.width < 980);
    const listW = Math.max(150, Math.min(360, this.widths.list ?? 220));
    const chatW = Math.max(260, Math.min(560, this.widths.chat ?? 360));

    let body;
    if (fullChat) {
      body = this.renderChat(t);
    } else if (listVisible && this.showChat) {
      body = h_resizable("grill-lcc").size_full()
        .on_resize((sizes) => this.saveWidths("lcc", sizes))
        .child(resizable_panel().size(listW).size_range(150, 360).child(this.renderList(t)))
        .child(resizable_panel().size_range(300).child(this.renderQuestionCenter(t)))
        .child(resizable_panel().size(chatW).size_range(260, 560).child(this.renderChat(t)));
    } else if (listVisible) {
      body = h_resizable("grill-lc").size_full()
        .on_resize((sizes) => this.saveWidths("lc", sizes))
        .child(resizable_panel().size(listW).size_range(150, 360).child(this.renderList(t)))
        .child(resizable_panel().size_range(260).child(this.renderQuestionCenter(t)));
    } else if (this.showChat) {
      body = h_resizable("grill-cc").size_full()
        .on_resize((sizes) => this.saveWidths("cc", sizes))
        .child(resizable_panel().size_range(260).child(this.renderQuestionCenter(t)))
        .child(resizable_panel().size(chatW).size_range(260, 560).child(this.renderChat(t)));
    } else {
      body = this.renderQuestionCenter(t);
    }

    return v_flex()
      .id("grill-root")
      .size_full()
      .bg(t.background)
      .text_color(t.foreground)
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.onKeyDown(e, cx))
      .on_size_change((size, cx) => {
        if (Math.abs(size.width - this.size.width) > 20 || Math.abs(size.height - this.size.height) > 20) {
          this.size = size;
          cx.notify();
        }
      })
      .child(this.renderHeader(t))
      .child(div().flex_1().min_h(0).w_full().child(body))
      .child(this.renderFooter(t));
  }
}
