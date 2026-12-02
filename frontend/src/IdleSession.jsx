import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { ACTIVITY_EVENTS, ACTIVITY_KEY, countdownText, createIdleTracker, idlePolicy, idleWarningText, personActivity } from "./idleSession";

function browserStorage() {
  try {
    return window.localStorage;
  } catch {
    return null; // blocked: this tab keeps its own clock
  }
}

// Automatic sign-out after inactivity (idleSession.js has the rules). Rendered while someone is signed in; when it
// unmounts (sign-out) every listener and timer is removed. onSignOut("idle") when time is up, onSignOut("logout") for
// Sign out now.
export default function IdleSignOut({ policy, onSignOut }) {
  const [warning, setWarning] = useState(null); // the countdown while the warning shows
  const tracker = useRef(null);
  const signOut = useRef(onSignOut);
  signOut.current = onSignOut;
  const idleMinutes = policy?.idle_minutes;
  const warningSeconds = policy?.warning_seconds;

  useEffect(() => {
    if (!idlePolicy(policy).idleMs) return undefined; // turned off on the server (SESSION_IDLE_MINUTES=0)
    const t = createIdleTracker({
      policy,
      storage: browserStorage(),
      report: () => api.reportActivity().catch(() => {}), // a 401 here signs out through the usual path
      onChange: (state) => setWarning(state.phase === "warning" ? state : null),
      onExpire: () => signOut.current("idle"),
    });
    tracker.current = t;
    let pointer = null; // where the mouse last was: a mousemove counts only when it really moved
    const onActivity = (event) => {
      const seen = personActivity(event, pointer);
      pointer = seen.last;
      if (seen.counts) t.activity();
    };
    const onWake = () => t.check(); // a tab coming back from the background or a sleeping computer
    const onStorage = (event) => event.key === ACTIVITY_KEY && t.check(); // activity or Continue in another tab
    const options = { capture: true, passive: true };
    ACTIVITY_EVENTS.forEach((name) => window.addEventListener(name, onActivity, options));
    document.addEventListener("visibilitychange", onWake);
    window.addEventListener("focus", onWake);
    window.addEventListener("storage", onStorage);
    t.start();
    return () => {
      t.stop();
      tracker.current = null;
      ACTIVITY_EVENTS.forEach((name) => window.removeEventListener(name, onActivity, options));
      document.removeEventListener("visibilitychange", onWake);
      window.removeEventListener("focus", onWake);
      window.removeEventListener("storage", onStorage);
    };
  }, [idleMinutes, warningSeconds]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!warning) return null;
  return (
    <IdleWarning
      minutes={idlePolicy(policy).idleMs / 60000}
      secondsLeft={warning.secondsLeft}
      onContinue={() => tracker.current?.continueSession()}
      onSignOut={() => signOut.current("logout")}
    />
  );
}

export function IdleWarning({ minutes, secondsLeft, onContinue, onSignOut }) {
  const button = useRef(null);
  useEffect(() => {
    button.current?.focus();
    const key = (e) => e.key === "Escape" && onContinue(); // Escape keeps the session, like Continue Session
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="modal-backdrop idle-backdrop">
      <section className="modal small-modal idle-warning" role="alertdialog" aria-modal="true" aria-labelledby="idle-title" aria-describedby="idle-text">
        <header className="modal-header">
          <h2 id="idle-title">Are you still there?</h2>
        </header>
        <div className="modal-body">
          <p id="idle-text">{idleWarningText(minutes)}</p>
          <p className="idle-countdown" aria-live="off">
            Signing out in <b>{countdownText(secondsLeft)}</b>
          </p>
        </div>
        <div className="modal-footer">
          <button type="button" className="sf-button" onClick={onSignOut}>
            Sign out now
          </button>
          <button type="button" className="sf-button brand" ref={button} onClick={onContinue}>
            Continue Session
          </button>
        </div>
      </section>
    </div>
  );
}
