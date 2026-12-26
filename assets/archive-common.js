/* Shared archive contract, escaping and the native single-item dialog. */
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);
}
function safeExternalUrl(raw) {
  if (typeof raw !== "string" || !/^https?:\/\//i.test(raw)) return "";
  try {
    const url = new URL(raw);
    return ["http:", "https:"].includes(url.protocol) && url.hostname ? url.href : "";
  } catch (_) { return ""; }
}
function validReportDate(date) {
  if (typeof date !== "string" || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(date) || date.startsWith("0000")) return false;
  const parsed = new Date(date + "T00:00:00Z");
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0,10) === date;
}
function validArchiveCode(code) {
  return typeof code === "string" && /^[A-Z]{2,4}-[0-9][A-Z]?$/.test(code) && !/[\r\n]/.test(code);
}
function archiveBaseTags(item, parent) {
  for (const source of [item, parent]) {
    const tags = source && Array.isArray(source.tags) ?
      [...new Set(source.tags.filter(tag => typeof tag === "string" && tag))] : [];
    if (tags.length) return tags;
  }
  return ["strategy", "innovation"];
}
function validArchiveTag(tag) {
  return typeof tag === "string" && tag.length <= 40 && !/[^a-z0-9-]/.test(tag) &&
    /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(tag);
}
function suggestedArchiveTags(item, base) {
  return [...new Set((Array.isArray(item.suggestedTags) ? item.suggestedTags : [])
    .map(entry => entry && entry.tag).filter(tag => validArchiveTag(tag) && !base.includes(tag)))];
}
function collectExtraTags(base, chosen, input) {
  const tags = [...chosen];
  if (input !== "") tags.push(...input.split(",").map(tag => tag.replace(/^ +| +$/g, "")));
  const invalid = tags.find(tag => !validArchiveTag(tag));
  if (invalid !== undefined) {
    const label = invalid.length > 40 ? invalid.slice(0, 40) + "…" : invalid;
    return {error: invalid ? `標籤「${label}」格式不符，請修正後再送出。` : "標籤不可為空，請修正後再送出。"};
  }
  const extraTags = [...new Set(tags)].filter(tag => !base.includes(tag));
  return extraTags.length > 10 ? {error:"最多新增 10 個標籤，請減少後再送出。"} : {extraTags};
}
function buildArchiveIssueUrl(date, code, target, extraTags = []) {
  if (!validReportDate(date) || !validArchiveCode(code) || !["both","zotero"].includes(target)) throw new Error("典藏格式不符");
  if (!Array.isArray(extraTags) || extraTags.length > 10 || extraTags.some(tag => !validArchiveTag(tag))) throw new Error("標籤格式不符");
  const title = `典藏 ${date} ${code}`;
  const body = `date: ${date}\ncode: ${code}\ntarget: ${target}` +
    (extraTags.length ? `\ntags: ${[...new Set(extraTags)].join(", ")}` : "");
  return "https://github.com/simonyu26/npo-daily-briefing/issues/new?labels=" + encodeURIComponent("典藏") +
    "&title=" + encodeURIComponent(title) + "&body=" + encodeURIComponent(body);
}

const TARGET_KEY = "npo-daily-briefing:archive-target:v1";
let archiveDialog, archivePending, archiveOpener, lastTarget = "both";
function archiveSelect(button, selected) {
  button.setAttribute("aria-pressed", String(selected));
  button.textContent = (selected ? "✓ " : "") + button.dataset.label;
}
function setupArchiveDialog() {
  if (archiveDialog) return archiveDialog;
  archiveDialog = document.createElement("dialog");
  archiveDialog.id = "tag-modal";
  archiveDialog.setAttribute("aria-labelledby","tag-modal-title");
  archiveDialog.innerHTML = `
    <h2 id="tag-modal-title" tabindex="-1">典藏</h2>
    <p id="modal-item-title" class="dialog-item"></p>
    <fieldset><legend>存到哪裡</legend><div class="archive-options">
      <button class="btn" type="button" data-target="both" data-label="筆記庫＋Zotero" aria-pressed="false">筆記庫＋Zotero</button>
      <button class="btn" type="button" data-target="zotero" data-label="僅 Zotero" aria-pressed="false">僅 Zotero</button>
    </div></fieldset>
    <fieldset><legend>自動加上</legend><div id="modal-base-tags" class="archive-options"></div></fieldset>
    <fieldset id="modal-suggested" hidden><legend>建議標籤</legend><div id="modal-sug-list" class="archive-options"></div></fieldset>
    <fieldset>
      <label for="modal-custom-tags">自己加標籤（選填）</label>
      <div id="modal-tag-error" role="alert"></div>
      <input id="modal-custom-tags" type="text" autocomplete="off" aria-describedby="modal-tag-error modal-tag-note">
      <p id="modal-tag-note" class="dialog-note">以逗號分隔，最多新增 10 個小寫英數及連字號標籤。標籤會公開，請不要寫私人內容。</p>
    </fieldset>
    <div class="dialog-actions"><button type="button" class="btn primary" id="archive-confirm">前往 GitHub 送出</button>
      <button type="button" class="btn" id="archive-cancel">取消</button></div>`;
  document.body.append(archiveDialog);
  archiveDialog.querySelectorAll("[data-target]").forEach(button => button.addEventListener("click", () => {
    if (!archivePending) return;
    archivePending.target = button.dataset.target;
    archiveDialog.querySelectorAll("[data-target]").forEach(b => archiveSelect(b, b === button));
  }));
  archiveDialog.querySelector("#modal-sug-list").addEventListener("click", event => {
    const button = event.target.closest("button[data-tag]");
    if (button) archiveSelect(button, button.getAttribute("aria-pressed") !== "true");
  });
  archiveDialog.querySelector("#archive-confirm").addEventListener("click", confirmTagModal);
  archiveDialog.querySelector("#archive-cancel").addEventListener("click", () => archiveDialog.close());
  archiveDialog.querySelector("#modal-custom-tags").addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      confirmTagModal();
    }
  });
  archiveDialog.addEventListener("close", () => {
    archivePending = null;
    if (archiveOpener && archiveOpener.isConnected) archiveOpener.focus({preventScroll:true});
    archiveOpener = null;
  });
  return archiveDialog;
}
function openTagModal(item, parent, date, opener = document.activeElement) {
  const dialog = setupArchiveDialog();
  if (dialog.open) return;
  try {
    const stored = localStorage.getItem(TARGET_KEY);
    if (["both","zotero"].includes(stored)) lastTarget = stored;
  } catch (_) { /* storage may be disabled; current session still works */ }
  const tags = archiveBaseTags(item, parent);
  archivePending = {date, code:item.code, target:lastTarget, tags};
  archiveOpener = opener;
  dialog.querySelector("#modal-item-title").textContent = item.titleZh || item.code;
  dialog.querySelectorAll("[data-target]").forEach(b => archiveSelect(b, b.dataset.target === lastTarget));
  dialog.querySelector("#modal-base-tags").innerHTML = tags.map(tag => `<span class="tag-chip">${escapeHtml(tag)}</span>`).join("");
  const suggestions = suggestedArchiveTags(item, tags);
  dialog.querySelector("#modal-suggested").hidden = !suggestions.length;
  dialog.querySelector("#modal-sug-list").innerHTML = suggestions.map(tag =>
    `<button type="button" class="btn" data-tag="${escapeHtml(tag)}" data-label="${escapeHtml(tag)}" aria-pressed="false">${escapeHtml(tag)}</button>`).join("");
  dialog.querySelector("#modal-custom-tags").value = "";
  dialog.querySelector("#modal-tag-error").textContent = "";
  dialog.showModal();
  dialog.querySelector("#tag-modal-title").focus();
}
function showArchiveError(error, input, message) {
  error.textContent = message;
  input.focus({preventScroll:true});
  input.scrollIntoView({block:"nearest"});
  error.scrollIntoView({block:"nearest"});
}
function confirmTagModal() {
  if (!archivePending || !archiveDialog.open) return;
  const error = archiveDialog.querySelector("#modal-tag-error");
  const input = archiveDialog.querySelector("#modal-custom-tags");
  const chosen = Array.from(archiveDialog.querySelectorAll("[data-tag][aria-pressed=true]"), button => button.dataset.tag);
  const result = collectExtraTags(archivePending.tags, chosen, input.value);
  if (result.error) {
    showArchiveError(error, input, result.error);
    return;
  }
  try {
    const url = buildArchiveIssueUrl(archivePending.date, archivePending.code, archivePending.target, result.extraTags);
    lastTarget = archivePending.target;
    try { localStorage.setItem(TARGET_KEY, lastTarget); } catch (_) { }
    window.open(url, "_blank", "noopener");
    archiveDialog.close();
    const status = document.getElementById("archive-status");
    if (status) status.textContent = "請在 GitHub 按 Submit，才會送出典藏要求；完成後請看 issue 回覆。";
  } catch (_) {
    showArchiveError(error, input, "典藏格式不符，請確認後再送出。");
  }
}
