import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { dateTime } from "./format";
import OutreachRecordDrafts from "./OutreachRecordDrafts";
import { Icon } from "./ui";

const COMMANDS = [["AI1", "Cold email"], ["AI2", "Follow up email"], ["AI3", "LinkedIn message"], ["AI4", "LinkedIn follow up"], ["AI5", "Customer reply"]];
const LABELS = Object.fromEntries(COMMANDS);
const ANGLES = [
  "Assess AI readiness",
  "Build an AI Intelligence on existing solutions and processes",
  "Develop tailored AI solutions",
  "Modernize data foundations",
  "Scale AI securely across the enterprise",
];
// The hint asks for A1 to A5; AI1 to AI5 and a bare 1 to 5 work too.
const commandCode = (text) => text.trim().toUpperCase().replace(/\s+/g, "").match(/^(?:AI?)?([1-5])$/);
// A command on the last line of a pasted profile must start with A, so a profile ending in a number is never a command.
const trailingCode = (line) => line.toUpperCase().replace(/\s+/g, "").match(/^AI?([1-5])$/);
const empty = { usedStats: [], messages: {}, angles: {}, subjects: {}, openings: {}, angleIndex: 0, lastAngle: "" };
const HISTORY_PREF = "salestrack-outreach-history";
// A5: how the agent read the customer's reply
const SITUATIONS = {
  interested: "Interested", question: "Question", meeting_time: "Meeting time", not_now: "Not now",
  not_interested: "Not interested", referral: "Referral", unsubscribe: "Unsubscribe", out_of_office: "Out of office",
};
// An email draft has a subject; a reply (A5) is an email when it answers an email
const emailDraft = (draft) => draft.command_code === "AI1" || draft.command_code === "AI2" || (draft.command_code === "AI5" && draft.channel !== "linkedin");

// "aqr.com", "https://www.aqr.com/about" or "AQR Capital": a website is recognised, anything else is a company name
const siteOrName = (text) => {
  const value = text.trim();
  const host = value.toLowerCase().replace(/^[a-z][a-z0-9+.-]*:\/\//, "").split(/[/?#]/)[0].replace(/^www\./, "");
  return /^[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(host) ? { domain: host } : { company: value };
};

// Under a draft that has no company website: type the website or company name and the draft is made again
function MissingSite({ busy, onSubmit }) {
  const [text, setText] = useState("");
  const submit = (event) => {
    event.preventDefault();
    if (text.trim() && !busy) onSubmit(siteOrName(text));
  };
  return (
    <form className="outreach-site-form" onSubmit={submit}>
      <input value={text} onChange={(e) => setText(e.target.value)} disabled={busy} maxLength={200}
        placeholder="Company website or name, for example aqr.com" aria-label="Company website or name" />
      <button type="submit" className="sf-button brand small" disabled={busy || !text.trim()}>Update draft</button>
    </form>
  );
}

// The saved chats: one per prospect, newest first, searchable by person or company; rename and delete in place
function ChatHistory({ items, loading, current, busy, command, onCommand, onOpen, onNew, onRename, onDelete, onHide }) {
  const [filter, setFilter] = useState("");
  const [editing, setEditing] = useState(null); // { id, title }
  const [deleting, setDeleting] = useState(null);
  const [searching, setSearching] = useState(false);
  const toggleSearch = () => { if (searching) setFilter(""); setSearching(!searching); };
  const words = filter.trim().toLowerCase();
  const shown = items.filter((c) => [c.title, c.prospect_name, c.company].join(" ").toLowerCase().includes(words));
  const save = async () => {
    if (!editing) return;
    const { id, title } = editing;
    setEditing(null);
    if (title.trim()) await onRename(id, title.trim());
  };
  return (
    <aside className="ai-history outreach-history" aria-label="Outreach chats">
      {/* like the AI Assistant's chat history: the page title is only in the header */}
      <div className="ai-history-head outreach-side-head">
        <p className="ai-history-label">Chat history</p>
        <span className="outreach-side-tools">
          <button className={`icon-button${searching ? " on" : ""}`} onClick={toggleSearch} aria-label="Search chats" aria-expanded={searching} title="Search chats">
            <Icon name="search" size={16} />
          </button>
          <button className="icon-button ai-history-hide" onClick={onHide} aria-label="Hide chats" title="Hide chats">
            <Icon name="panel" size={17} />
          </button>
        </span>
      </div>
      <button className="sf-button brand ai-new" onClick={onNew} disabled={busy}>
        <Icon name="plus" size={15} /> New chat
      </button>
      {searching && (
        <label className="list-search ai-history-search outreach-side-search">
          <Icon name="search" size={14} />
          <input autoFocus value={filter} onChange={(e) => setFilter(e.target.value)}
            onKeyDown={(e) => e.key === "Escape" && toggleSearch()}
            placeholder="Search person or company" aria-label="Search chats by person or company" />
        </label>
      )}
      <p className="ai-history-label">Message type</p>
      <div className="outreach-side-commands" role="group" aria-label="Message type">
        {COMMANDS.map(([code, label]) => (
          <button key={code} className={`outreach-side-command${command === code ? " on" : ""}`} disabled={busy} onClick={() => onCommand(code)}>
            <span className="outreach-side-code">A{code.slice(2)}</span> {label}
          </button>
        ))}
      </div>
      <p className="ai-history-label">Recent chats</p>
      {loading && !items.length && <p className="ai-history-empty">Loading…</p>}
      {!loading && !items.length && <p className="ai-history-empty">Your outreach chats appear here.</p>}
      {!!items.length && !shown.length && <p className="ai-history-empty">No chats match “{filter.trim()}”.</p>}
      <ul className="ai-history-list">
        {shown.map((c) => (
          <li key={c.id} className={c.id === current ? "on" : ""}>
            {editing?.id === c.id ? (
              <form className="ai-rename" onSubmit={(e) => { e.preventDefault(); save(); }}>
                <input autoFocus value={editing.title} maxLength={120} aria-label="Chat name"
                  onChange={(e) => setEditing({ ...editing, title: e.target.value })}
                  onKeyDown={(e) => e.key === "Escape" && setEditing(null)} onBlur={save} />
              </form>
            ) : deleting === c.id ? (
              <div className="ai-delete">
                <span>Delete this chat?</span>
                <button className="sf-button small danger" onClick={() => { onDelete(c.id); setDeleting(null); }}>Delete</button>
                <button className="sf-button small" onClick={() => setDeleting(null)}>Keep</button>
              </div>
            ) : (
              <>
                <button className="ai-history-item" onClick={() => onOpen(c.id)} disabled={busy} title={c.title}>
                  <span className="ai-history-title">{c.title}</span>
                  <span className="ai-history-time">{dateTime(c.updated_at || c.created_at)}</span>
                </button>
                <span className="ai-history-actions">
                  <button className="icon-button" onClick={() => setEditing({ id: c.id, title: c.title })} aria-label={`Rename ${c.title}`} title="Rename">
                    <Icon name="edit" size={14} />
                  </button>
                  <button className="icon-button" onClick={() => setDeleting(c.id)} aria-label={`Delete ${c.title}`} title="Delete">
                    <Icon name="trash" size={14} />
                  </button>
                </span>
              </>
            )}
          </li>
        ))}
      </ul>
    </aside>
  );
}

// records: leads or opportunities from an Email button or the Send emails action; the agent writes their stage emails
export default function OutreachAgent({ lead = null, user, open, onClose, records = null, onBackToChat, onEmailSent }) {
  const [command, setCommand] = useState("AI1");
  const [memory, setMemory] = useState(empty);
  const [previousMessage, setPreviousMessage] = useState("");
  const [profileText, setProfileText] = useState(""); // what the user pasted (shown in the chat)
  // The profile text the server used, including text read from a screenshot: later drafts send it instead of the image.
  const [sourceText, setSourceText] = useState("");
  const [composerText, setComposerText] = useState("");
  const [profileReady, setProfileReady] = useState(false);
  const [profileSubmitted, setProfileSubmitted] = useState(false);
  const [profileUrl, setProfileUrl] = useState(lead?.linkedin_url || "");
  const [screenshot, setScreenshot] = useState(null);
  const [hadScreenshot, setHadScreenshot] = useState(false);
  // The prospect details the server read from this profile, sent with later drafts so it doesn't read them again.
  const [prospect, setProspect] = useState(null);
  const [angle, setAngle] = useState(ANGLES[0]);
  const [drafts, setDrafts] = useState([]); // every draft in this chat, oldest first
  const [replyMode, setReplyMode] = useState(false); // A5 chosen: the next text sent is the customer's reply
  const [replyShot, setReplyShot] = useState(null); // a screenshot of the customer's email, added after A5 was chosen
  const [chats, setChats] = useState([]);
  const [chatsLoading, setChatsLoading] = useState(false);
  const [historyShown, setHistoryShown] = useState(() => localStorage.getItem(HISTORY_PREF) !== "hidden");
  const chatIdRef = useRef(null);
  const [chatId, setChatIdState] = useState(null);
  const senderName = user?.full_name || "";
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const lastDraftRef = useRef(null);
  const uploadRef = useRef(null);
  const profileInputRef = useRef(null);
  // the chat box is one line high and grows with what's typed or pasted (up to about 6 lines)
  useEffect(() => {
    const box = profileInputRef.current;
    if (!box) return;
    box.style.height = "auto";
    box.style.height = `${Math.min(box.scrollHeight + 2, 150)}px`;
  }, [composerText]);

  const setChatId = (id) => {
    chatIdRef.current = id;
    setChatIdState(id);
  };

  // A new, empty chat. keepScreenshot: a screenshot just pasted starts the new chat.
  const resetChat = ({ keepScreenshot = false } = {}) => {
    setChatId(null);
    setDrafts([]);
    setMemory(empty);
    setProspect(null);
    setAngle(ANGLES[0]);
    setCommand("AI1");
    setPreviousMessage("");
    setProfileText("");
    setSourceText("");
    setHadScreenshot(false);
    setReplyMode(false);
    setReplyShot(null);
    setProfileReady(false);
    setProfileSubmitted(false);
    setProfileUrl(lead?.linkedin_url || "");
    setError("");
    if (!keepScreenshot) setScreenshot(null);
  };

  useEffect(() => {
    resetChat();
    setComposerText("");
  }, [lead?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!open) return;
    setChatsLoading(true);
    api.outreachChats().then(setChats).catch(() => {}).finally(() => setChatsLoading(false));
  }, [open]);

  useEffect(() => {
    const previousCode = command === "AI2" ? "AI1" : command === "AI4" ? "AI3" : "";
    setPreviousMessage(previousCode ? memory.messages[previousCode] || "" : "");
  }, [command, memory.messages]);

  useEffect(() => {
    if (drafts.length) lastDraftRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [drafts.length]);

  useEffect(() => {
    const input = profileInputRef.current;
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 160)}px`;
    input.style.overflowY = input.scrollHeight > 160 ? "auto" : "hidden";
  }, [composerText, profileReady]);

  const toggleHistory = () => {
    const shown = !historyShown;
    setHistoryShown(shown);
    localStorage.setItem(HISTORY_PREF, shown ? "shown" : "hidden");
  };

  // Saves the chat after each draft: created on the first draft, updated after that. Newest moves to the top.
  const saveChat = async (state, person) => {
    const body = { prospect_name: person?.name || "", company: person?.company || "", state };
    if (!chatIdRef.current && !person?.name) body.title = "Customer reply"; // a reply with no name found in it
    const saved = chatIdRef.current ? await api.saveOutreachChat(chatIdRef.current, body) : await api.createOutreachChat(body);
    setChatId(saved.id);
    setChats((list) => [saved, ...list.filter((c) => c.id !== saved.id)]);
  };

  // fresh: a new profile typed into an open chat starts a new chat, so nothing of the earlier prospect is sent.
  const generate = async (requestedCommand = command, { profile, image, fromComposer = false, fresh = false, redo = null, site = null, reply = null } = {}) => {
    // redo: the same draft made again after the company website or name was added: same angle, same place in the chat
    const redoStat = redo && Number.isInteger(redo.stat_id) ? redo.stat_id : null;
    const redoUsed = (() => {
      const used = [...memory.usedStats];
      const at = redoStat === null ? -1 : used.lastIndexOf(redoStat);
      if (at >= 0) used.splice(at, 1);
      return used;
    })();
    const base = fresh
      ? { memory: empty, prospect: null, drafts: [], sourceText: "", angle: ANGLES[0], hadScreenshot: false }
      : redo
        ? { memory: { ...memory, usedStats: redoUsed }, prospect: { ...(prospect || {}), ...(site?.domain ? { company_domain: site.domain } : {}), ...(site?.company ? { company: site.company } : {}) },
            drafts, sourceText, angle: ANGLES.includes(redo.angle) ? redo.angle : angle, hadScreenshot }
        : { memory, prospect, drafts, sourceText, angle, hadScreenshot };
    let messageProfile = profile ?? profileText;
    const imageProfile = fresh ? image : image || screenshot; // a new chat never reuses the previous chat's screenshot
    if ((!profileReady || fresh) && requestedCommand !== "AI5") {
      const pendingProfile = (profile ?? composerText).trim();
      if (!fromComposer || (!pendingProfile && !imageProfile?.data)) {
        setError("Send a prospect profile or screenshot first, then choose a message type.");
        return;
      }
      messageProfile = pendingProfile;
      setProfileText(messageProfile);
      setProfileReady(true);
      setProfileSubmitted(true);
      setComposerText("");
    }
    if (redo) requestedCommand = redo.command_code;
    const isReply = requestedCommand === "AI5";
    // A5 works from the reply alone: the pasted text and/or a screenshot of the email (read by OCR), nothing from A1 to A4
    const replyImage = isReply ? image || replyShot || (!profileReady ? screenshot : null) : null;
    if (isReply && !reply?.trim() && !replyImage?.data) {
      setError("Paste the customer's reply or add a screenshot of it.");
      return;
    }
    const previousCode = requestedCommand === "AI2" ? "AI1" : requestedCommand === "AI4" ? "AI3" : "";
    const priorMessage = isReply
      ? ""
      : (!fresh && !redo && requestedCommand === command ? previousMessage : "") || (previousCode ? base.memory.messages[previousCode] || "" : "");
    setCommand(requestedCommand);
    setError("");
    if (previousCode && !priorMessage.trim()) {
      setError("Paste the earlier message before creating a follow up.");
      return;
    }
    // After the first draft, the text the server already read (from a screenshot too) is sent instead of the image.
    const useSource = !!base.sourceText;
    setBusy(true);
    try {
      const draft = await api.outreachGenerate({
        lead_id: lead?.id || null,
        command_code: requestedCommand,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
        selected_angle: base.angle,
        linkedin_profile_data: isReply ? "" : useSource ? base.sourceText : messageProfile,
        linkedin_url: profileUrl,
        linkedin_screenshot: isReply ? replyImage?.data || "" : useSource ? "" : imageProfile?.data || "",
        screenshot_mime: (isReply ? replyImage?.mimeType : imageProfile?.mimeType) || "image/png",
        used_stats: base.memory.usedStats,
        previous_message: priorMessage,
        previous_angle: redo || isReply ? "" : base.memory.lastAngle || "",
        previous_subject: isReply || redo ? "" : base.memory.subjects.AI1 || "",
        previous_opening: redo || isReply ? "" : base.memory.openings.AI1 || "",
        regenerate: !!redo,
        prospect_reply: isReply ? reply.trim() : "",
        reply_channel: "", // the agent reads it from the reply
        sender_name: senderName.trim(),
        prospect_name: base.prospect?.name || "",
        prospect_first_name: base.prospect?.first_name || "",
        prospect_title: base.prospect?.title || "",
        prospect_company: base.prospect?.company || "",
        company_domain: base.prospect?.company_domain || "",
      });
      const usedAngle = ANGLES.includes(draft.angle) ? draft.angle : base.angle;
      const nextMemory = isReply ? base.memory : {
        ...base.memory,
        usedStats: [...base.memory.usedStats, draft.stat_id].slice(-100),
        messages: { ...base.memory.messages, [requestedCommand]: draft.body },
        angles: { ...base.memory.angles, [requestedCommand]: usedAngle },
        subjects: { ...base.memory.subjects, ...(requestedCommand === "AI1" ? { AI1: draft.subject } : {}) },
        openings: { ...base.memory.openings, ...(requestedCommand === "AI1" ? { AI1: draft.body.split("\n")[0] } : {}) },
        angleIndex: redo ? memory.angleIndex : (ANGLES.indexOf(usedAngle) + 1) % ANGLES.length,
        lastAngle: redo ? memory.lastAngle : usedAngle,
      };
      const entry = {
        id: redo ? redo.id : `${Date.now()}`,
        command_code: requestedCommand,
        subject: draft.subject,
        body: draft.body,
        notes: draft.notes || [],
        angle: usedAngle,
        missing_site: !!draft.missing_site,
        situation: draft.situation || "",
        channel: draft.channel || "",
        no_draft: !!draft.no_draft,
        reply: isReply ? draft.reply_read || reply.trim() : "",
        stat_id: draft.stat_id,
        stat_source: draft.stat_source,
        created_at: redo?.created_at || new Date().toISOString(),
      };
      const nextDrafts = redo ? base.drafts.map((d) => (d.id === redo.id ? entry : d)) : [...base.drafts, entry];
      const nextProspect = draft.prospect || base.prospect;
      const nextSource = draft.profile_text || base.sourceText || messageProfile;
      const nextAngle = redo || isReply ? angle : ANGLES[nextMemory.angleIndex];
      const nextHadScreenshot = base.hadScreenshot || (!useSource && !!imageProfile?.data);
      setMemory(nextMemory);
      setAngle(nextAngle);
      setProspect(nextProspect);
      setSourceText(nextSource);
      setHadScreenshot(nextHadScreenshot);
      setDrafts(nextDrafts);
      setReplyMode(false);
      if (isReply) {
        setReplyShot(null);
        if (!profileReady) setScreenshot(null);
        setComposerText("");
        setProfileReady(true); // a reply needs no profile: the chat starts from the customer's reply
        setProfileSubmitted(true);
      }
      setCommand(requestedCommand);
      try {
        await saveChat({
          profileText: messageProfile, sourceText: nextSource, profileUrl, hadScreenshot: nextHadScreenshot,
          memory: nextMemory, drafts: nextDrafts, prospect: nextProspect, angle: nextAngle, command: requestedCommand,
        }, nextProspect);
      } catch (e) {
        setError(`The draft is ready, but the chat could not be saved: ${e.message || "please try again."}`);
      }
    } catch (e) {
      setError(e.message || "Could not generate the outreach message.");
    } finally {
      setBusy(false);
    }
  };

  const openChat = async (id) => {
    if (busy || id === chatIdRef.current) return;
    setError("");
    try {
      const chat = await api.outreachChat(id);
      const state = chat.state || {};
      const savedMemory = { ...empty, ...(state.memory || {}) };
      setChatId(chat.id);
      setDrafts(Array.isArray(state.drafts) ? state.drafts : []);
      setMemory(savedMemory);
      setProspect(state.prospect || null);
      setAngle(ANGLES.includes(state.angle) ? state.angle : ANGLES[savedMemory.angleIndex % ANGLES.length]);
      setCommand(state.command || "AI1");
      setProfileText(state.profileText || "");
      setSourceText(state.sourceText || state.profileText || "");
      setHadScreenshot(!!state.hadScreenshot);
      setProfileUrl(state.profileUrl || "");
      setScreenshot(null);
      setComposerText("");
      setProfileReady(!!(state.sourceText || state.profileText || (Array.isArray(state.drafts) && state.drafts.length)));
      setProfileSubmitted(true);
      setReplyMode(false);
      setReplyShot(null);
    } catch (e) {
      setError(e.message || "The chat could not be opened.");
    }
  };

  const renameChat = async (id, title) => {
    try {
      const saved = await api.renameOutreachChat(id, title);
      setChats((list) => list.map((c) => (c.id === id ? saved : c)));
    } catch (e) {
      setError(e.message || "The chat could not be renamed.");
    }
  };

  const deleteChat = async (id) => {
    try {
      await api.deleteOutreachChat(id);
      setChats((list) => list.filter((c) => c.id !== id));
      if (id === chatIdRef.current) resetChat();
    } catch (e) {
      setError(e.message || "The chat could not be deleted.");
    }
  };

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => {
      if (records?.length) {
        if (event.key === "Escape") onClose?.();
        return;
      }
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(event.target?.tagName) || event.target?.isContentEditable || event.altKey || event.ctrlKey || event.metaKey) return;
      const number = Number(event.key);
      if (number >= 1 && number <= 4) {
        event.preventDefault();
        generate(`AI${number}`);
      }
      if (number === 5) {
        event.preventDefault();
        startReply();
      }
      if (event.key === "Escape") onClose?.();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const copy = async (draft) => {
    const isEmail = emailDraft(draft);
    const text = isEmail ? `Subject: ${draft.subject}\n\n${draft.body}` : draft.body;
    const linkedinUrl = /^https?:\/\/(?:[a-z0-9-]+\.)*linkedin\.com\//i.test(profileUrl || "") ? profileUrl : "";
    if (!isEmail && linkedinUrl) window.open(linkedinUrl, "_blank", "noopener,noreferrer");
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      setError("Clipboard access was blocked. Select and copy the message manually.");
    }
  };

  // Splits "profile text ... A1" into the profile and the command on its last line (if any).
  const splitProfile = (text, withImage) => {
    const lines = text.trim().split("\n");
    const lastLine = lines[lines.length - 1].trim();
    const code = lines.length > 1 || !withImage ? trailingCode(lastLine) : commandCode(lastLine);
    return { code, profile: (code ? lines.slice(0, -1).join("\n") : text).trim() };
  };

  // Enter sends. Alt+Enter (like Shift+Enter) starts a new line, so a pasted profile can be followed by A1 to A4 on its own line.
  const composerKey = (event) => {
    if (event.key !== "Enter" || event.nativeEvent?.isComposing) return;
    event.preventDefault();
    if (event.altKey || event.shiftKey) {
      const box = event.currentTarget;
      const start = box.selectionStart;
      const end = box.selectionEnd;
      setComposerText(composerText.slice(0, start) + "\n" + composerText.slice(end));
      requestAnimationFrame(() => { box.selectionStart = box.selectionEnd = start + 1; });
      return;
    }
    submitProfile();
  };

  // A5: the next text sent is what the customer wrote back
  const startReply = () => {
    if (busy) return;
    setReplyMode(true);
    setError("");
    setComposerText("");
    profileInputRef.current?.focus();
  };

  const pickCommand = (code) => (code === "AI5" ? startReply() : generate(code, { fromComposer: true }));

  const submitProfile = () => {
    if (!profileReady) {
      // A5 works without a profile: the customer's reply, after A5 was chosen or with A5 on its own last line
      if (replyMode && !commandCode(composerText)) {
        generate("AI5", { reply: composerText });
        return;
      }
      // A command typed with the profile ("A1" on its own line, or alone next to a pasted screenshot)
      // submits the profile and generates that draft in one step.
      const { code, profile } = splitProfile(composerText, !!screenshot?.data);
      if (code && code[1] === "5") {
        if (profile || screenshot?.data) generate("AI5", { reply: profile });
        else startReply();
        return;
      }
      if (!profile && !screenshot?.data) {
        setError(code ? "Paste a LinkedIn profile or add a screenshot along with the command." : "Paste a LinkedIn profile or upload a screenshot first.");
        profileInputRef.current?.focus();
        return;
      }
      if (code) {
        generate(`AI${code[1]}`, { profile, fromComposer: true });
        return;
      }
      setProfileText(profile);
      setProfileReady(true);
      setProfileSubmitted(true);
      setComposerText("");
      setCommand("AI1");
      setError("");
      return;
    }
    const typed = commandCode(composerText);
    if (typed) {
      if (typed[1] === "5") {
        startReply();
        return;
      }
      setComposerText("");
      generate(`AI${typed[1]}`);
      return;
    }
    if (replyMode) {
      generate("AI5", { reply: composerText });
      return;
    }
    // Anything else typed into an open chat is a new prospect's profile: this chat is already saved, a new one starts.
    const { code, profile } = splitProfile(composerText, false);
    if (code && code[1] === "5") {
      // the customer's reply with A5 on its own last line
      generate("AI5", { reply: profile });
      return;
    }
    if (profile.length < 15) {
      setError("Enter A1, A2, A3 or A4 to create a draft, or paste a new profile to start a new chat.");
      profileInputRef.current?.focus();
      return;
    }
    resetChat();
    if (code) {
      generate(`AI${code[1]}`, { profile, fromComposer: true, fresh: true });
      return;
    }
    setProfileText(profile);
    setProfileReady(true);
    setProfileSubmitted(true);
    setComposerText("");
  };

  const readProfileScreenshot = (file) => {
    if (!file || !["image/png", "image/jpeg", "image/webp"].includes(file.type)) {
      setError("Choose a PNG, JPEG or WebP screenshot.");
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      setError("The screenshot is too large. Choose an image under 5 MB.");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const [meta, data] = String(reader.result).split(",");
      if (!data || data.length > 7_000_000) {
        setError("The screenshot could not be prepared. Choose a smaller image and try again.");
        return;
      }
      const shot = { mimeType: meta.match(/data:(.*?);/)?.[1] || file.type, data };
      if (replyMode) {
        setReplyShot(shot); // a picture of the customer's reply (A5): the open chat stays
        setError("");
        return;
      }
      // a new screenshot is a new prospect: a new chat starts (the open one is already saved)
      resetChat({ keepScreenshot: true });
      setScreenshot(shot);
    };
    reader.onerror = () => setError("The screenshot could not be read. Try pasting it again or choose the file.");
    reader.readAsDataURL(file);
  };

  const pasteProfile = (event) => {
    const imageItem = [...(event.clipboardData?.items || [])].find((item) => item.type.startsWith("image/"));
    const imageFile = [...(event.clipboardData?.files || [])].find((file) => file.type.startsWith("image/"));
    const file = imageFile || imageItem?.getAsFile();
    if (file) {
      event.preventDefault();
      readProfileScreenshot(file);
    }
    // Text pastes remain in the composer until the user submits with the arrow.
  };

  const needsPrevious = command === "AI2" || command === "AI4";
  const previousCode = command === "AI2" ? "AI1" : command === "AI4" ? "AI3" : "";
  const hasSavedPrevious = !!memory.messages[previousCode]?.trim();
  if (!open) return null;
  if (records?.length) {
    const count = records.length;
    return <div className="outreach-agent-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose?.(); }}>
      <aside className="outreach-agent-panel outreach-chat-panel record-drafts-panel" role="dialog" aria-modal="true" aria-labelledby="outreach-agent-title">
        <div className="outreach-main">
          <header className="outreach-agent-header outreach-chat-header">
            <div className="outreach-title-row">
              <div>
                <h2 id="outreach-agent-title">Outreach Agent</h2>
                <p className="outreach-subtitle">{count === 1 ? `Email for ${records[0].name || "this record"}, based on its stage` : `Emails for ${count} records, each based on its stage`}</p>
              </div>
            </div>
            <div className="outreach-header-actions">
              <button className="sf-button" onClick={() => onBackToChat?.()}>Open chat</button>
              <button className="sf-button" aria-label="Close Outreach Agent" onClick={() => onClose?.()}>Close</button>
            </div>
          </header>
          <OutreachRecordDrafts key={records.map((r) => `${r.field}:${r.id}`).join(",")} records={records} onSent={onEmailSent} />
        </div>
      </aside>
    </div>;
  }
  return <div className="outreach-agent-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose?.(); }}>
      <aside className={`outreach-agent-panel outreach-chat-panel ${historyShown ? "with-history" : ""}`} role="dialog" aria-modal="true" aria-labelledby="outreach-agent-title" onPaste={pasteProfile}>
        {historyShown && <ChatHistory items={chats} loading={chatsLoading} current={chatId} busy={busy} command={command} onCommand={pickCommand} onOpen={openChat}
          onNew={() => { resetChat(); setComposerText(""); profileInputRef.current?.focus(); }}
          onRename={renameChat} onDelete={deleteChat} onHide={toggleHistory} />}
        <div className="outreach-main">
          <header className="outreach-agent-header outreach-chat-header">
            <div className="outreach-title-row">
              {!historyShown && <button className="icon-button outreach-history-show" onClick={toggleHistory} aria-label="Show chats" title="Show chats"><Icon name="panel" size={17} /></button>}
              <div>
                <h2 id="outreach-agent-title">Outreach Agent</h2>
                <p className="outreach-subtitle">Cold emails, LinkedIn messages and replies to customers</p>
              </div>
            </div>
            <div className="outreach-header-actions">
              {!historyShown && <button className="sf-button brand" onClick={() => { resetChat(); setComposerText(""); }} disabled={busy}><Icon name="plus" size={14} /> New chat</button>}
              <button className="sf-button" aria-label="Close Outreach Agent" onClick={() => onClose?.()}>Close</button>
            </div>
          </header>
          <div className="outreach-chat-body">
            {!profileSubmitted && !drafts.length && !busy && !error && <div className="outreach-welcome-message">Paste a prospect's LinkedIn profile or add a screenshot, then enter A1 for a cold email, A2 for an email follow up, A3 for a LinkedIn message or A4 for a LinkedIn follow up, and press the arrow. When the customer replies, enter A5 and paste their reply to get your answer. A5 needs no profile: choose A5, then paste the customer's reply or a screenshot of their email. You can also send the profile first and choose a message type after. Tip: add the company website (for example aqr.com) on its own line so the subject uses the company domain. Each prospect is saved as a chat you can search and reopen.</div>}
            {profileSubmitted && (profileText || sourceText || hadScreenshot || screenshot || !drafts.length) && <div className="outreach-user-message">{profileText || (hadScreenshot || screenshot ? "LinkedIn profile screenshot added" : "LinkedIn profile")}</div>}
            {profileSubmitted && !drafts.length && <p className="muted outreach-command-hint">Enter A1 for cold email, A2 for email follow up, A3 for LinkedIn message, A4 for LinkedIn follow up or A5 for a reply to the customer. You can also pick a message type from the list.</p>}
            {screenshot && profileSubmitted && <div className="outreach-screenshot-preview"><div className="outreach-image-thumb"><img src={`data:${screenshot.mimeType};base64,${screenshot.data}`} alt="Pasted LinkedIn profile screenshot" /></div></div>}
            {drafts.map((draft, index) => {
              const isEmail = emailDraft(draft);
              const linkedin = !isEmail;
              return <React.Fragment key={draft.id}>{draft.reply ? <div className="outreach-user-message">{draft.reply}</div> : null}<div ref={index === drafts.length - 1 ? lastDraftRef : undefined} className="outreach-chat-draft" aria-live="polite">
                <p className="outreach-draft-meta">{LABELS[draft.command_code] || draft.command_code}{draft.command_code === "AI5" ? (draft.situation ? ` · ${SITUATIONS[draft.situation] || draft.situation}` : "") : (draft.angle ? ` · ${draft.angle}` : "")}</p>
                {isEmail && <div className="outreach-draft-subject"><strong>Subject</strong><div>{draft.subject}</div></div>}
                {draft.body ? <div className="outreach-draft-body">{draft.body}</div> : null}
                {draft.notes?.map((note) => <p key={note} className="outreach-draft-note" role="note">{note}</p>)}
                {draft.missing_site && <MissingSite busy={busy} onSubmit={(site) => generate(draft.command_code, { redo: draft, site })} />}
                {draft.body ? <button className="outreach-icon-button outreach-copy-button" aria-label={linkedin ? "Copy message and open LinkedIn" : "Copy draft"} title={linkedin ? "Copy and open LinkedIn" : "Copy draft"} onClick={() => copy(draft)}><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h2"/></svg></button> : null}
              </div></React.Fragment>;
            })}
            {error && <p role="alert" className="error-text outreach-chat-error">{error}</p>}
            {busy && <p role="status" className="muted outreach-chat-status">Drafting your message...</p>}
            {replyMode && !busy && <p role="status" className="outreach-reply-hint">Paste what the customer wrote, or add a screenshot of their email, and press Enter. You can also paste it, press Alt+Enter and type A5.
              <button type="button" className="sf-button small" onClick={() => { setReplyMode(false); setComposerText(""); }}>Cancel</button></p>}
            {needsPrevious && !hasSavedPrevious && profileSubmitted && <label className="outreach-previous-message">Paste the earlier message this follows
              <textarea rows={3} value={previousMessage} onChange={(event) => setPreviousMessage(event.target.value)} placeholder="Earlier email or LinkedIn message" />
            </label>}
          </div>
          <footer className="outreach-chat-footer">
            {!historyShown && <div className="outreach-command-grid" role="group" aria-label="Message type">
              {COMMANDS.map(([code, label]) => <button key={code} className={`outreach-chip${command === code ? " on" : ""}`} aria-pressed={command === code} disabled={busy} onClick={() => pickCommand(code)}><span className="outreach-side-code">A{code.slice(2)}</span>{label}</button>)}
            </div>}
            <div className="outreach-composer">
              <input ref={uploadRef} type="file" accept="image/png,image/jpeg,image/webp" className="outreach-hidden-upload" onChange={(event) => { readProfileScreenshot(event.target.files?.[0]); event.target.value = ""; }} />
              {((screenshot && !profileSubmitted) || replyShot) && <div className="outreach-attachments">
                {screenshot && !profileSubmitted && <div className="outreach-composer-attachment"><img src={`data:${screenshot.mimeType};base64,${screenshot.data}`} alt="Screenshot ready to send" /><button className="outreach-image-remove" aria-label="Remove screenshot" title="Remove screenshot" onClick={() => setScreenshot(null)}>×</button></div>}
                {replyShot && <div className="outreach-composer-attachment"><img src={`data:${replyShot.mimeType};base64,${replyShot.data}`} alt="Customer reply screenshot ready to send" /><button className="outreach-image-remove" aria-label="Remove screenshot" title="Remove screenshot" onClick={() => setReplyShot(null)}>×</button></div>}
              </div>}
              <div className="ai-input-row outreach-input-row">
                <button type="button" className="ai-tool" aria-label="Attach a screenshot" title="Attach a screenshot (PNG, JPG or WEBP)" disabled={busy} onClick={() => uploadRef.current?.click()}><Icon name="clip" size={18} /></button>
                <textarea ref={profileInputRef} data-profile-input="true" rows={1} maxLength={12000} value={composerText} onChange={(event) => setComposerText(event.target.value)} placeholder={replyMode ? "Paste the customer's reply or add a screenshot of it, then press Enter" : profileReady ? "Type A1 to A5, or paste a new profile or the customer's reply" : (screenshot ? "Type A1, A2, A3 or A4 and press Enter" : "Paste a LinkedIn profile or add a screenshot, then type A1 to A4")} aria-label="Message the Outreach Agent" onKeyDown={composerKey} />
                <button className="ai-send outreach-send" aria-label={busy ? "Drafting message" : "Generate draft"} title={busy ? "Drafting..." : "Generate draft"} disabled={busy} onClick={submitProfile}>{busy ? <span className="outreach-spinner" aria-hidden="true" /> : <Icon name="up" size={18} />}</button>
              </div>
            </div>
          </footer>
        </div>
      </aside>
    </div>;
}
