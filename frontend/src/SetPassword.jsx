import React, { useEffect, useState } from "react";
import { api } from "./api";
import { newPasswordProblems } from "./domain";
import { LoginIcon, SignInLayout } from "./Login";

// The page a password link opens (#/set-password/<token>): a new user's "Set your password" email, or the reset link
// from Forgot password. The link is checked first, so an expired or used link says so before anything is typed.
// The token stays in the address after the #, which the browser never sends to the server.
export default function SetPassword({ token, onDone }) {
  const [link, setLink] = useState(null); // { purpose, email, full_name } once checked
  const [linkError, setLinkError] = useState("");
  const [values, setValues] = useState({ password: "", confirm: "" });
  const [problems, setProblems] = useState({});
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const [busy, setBusy] = useState(false);
  const [show, setShow] = useState(false);

  useEffect(() => {
    api.checkPasswordLink(token).then(setLink, (err) => setLinkError(err.message));
  }, [token]);

  const set = (name) => (e) => {
    setValues((v) => ({ ...v, [name]: e.target.value }));
    setProblems((p) => ({ ...p, [name]: undefined }));
  };
  const submit = async (event) => {
    event.preventDefault();
    setError("");
    const found = newPasswordProblems(values);
    setProblems(found);
    if (found.password || found.confirm) {
      document.getElementById(found.password ? "new-password" : "confirm-password")?.focus();
      return;
    }
    setBusy(true);
    try {
      setDone((await api.setPassword(token, values.password)).message);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  const setup = link?.purpose === "setup";
  const liveProblems = newPasswordProblems(values);
  const passwordRule = values.password
    ? liveProblems.password || "Password meets all requirements."
    : "At least 8 characters, including an uppercase letter, a number, and a special character.";
  const field = (name, id, label, autoComplete) => (
    <div className="signin-control">
      <label htmlFor={id}>{label}</label>
      <div className={`signin-field${problems[name] ? " invalid" : ""}`}>
        <LoginIcon name="lock" />
        <input id={id} type={show ? "text" : "password"} autoComplete={autoComplete} value={values[name]} onChange={set(name)}
          required disabled={busy} autoFocus={name === "password"} aria-invalid={problems[name] ? true : undefined}
          aria-describedby={problems[name] ? `${id}-problem` : name === "password" ? "new-password-rule" : undefined} />
        {name === "password" && (
          <button className="signin-visibility" type="button" aria-label={show ? "Hide passwords" : "Show passwords"} aria-pressed={show} onClick={() => setShow((v) => !v)}>
            <LoginIcon name={show ? "eye" : "eyeOff"} />
          </button>
        )}
      </div>
      {problems[name] && <p id={`${id}-problem`} className="signin-field-problem">{problems[name]}</p>}
    </div>
  );

  return (
    <SignInLayout>
      <div className="signin-card">
        <h2 id="signin-title">{link ? (setup ? "Set your password" : "Reset your password") : "Password link"}</h2>
        {linkError ? (
          <>
            <div className="signin-error" role="alert">{linkError}</div>
            <button className="signin-submit signin-after" type="button" onClick={onDone}>Go to sign in</button>
          </>
        ) : !link ? (
          <p className="signin-intro" role="status">Checking your link…</p>
        ) : done ? (
          <>
            <p className="signin-password-help" role="status">{done}</p>
            <button className="signin-submit signin-after" type="button" onClick={onDone} autoFocus>Go to sign in</button>
          </>
        ) : (
          <>
            <p className="signin-intro">
              {setup ? `Welcome to SalesTrack, ${link.full_name}. ` : ""}Choose a password for <strong>{link.email}</strong>.
            </p>
            <form className="signin-form" onSubmit={submit} aria-busy={busy} noValidate>
              {error && <div className="signin-error" role="alert">{error}</div>}
              {field("password", "new-password", "New password", "new-password")}
              <p id="new-password-rule" className={`signin-rule${values.password && liveProblems.password ? " signin-password-invalid" : ""}`} role="status">{passwordRule}</p>
              {field("confirm", "confirm-password", "Confirm new password", "new-password")}
              <button className="signin-submit" type="submit" disabled={busy || Boolean(liveProblems.password || liveProblems.confirm)}>{busy ? "Saving…" : setup ? "Set password" : "Reset password"}</button>
            </form>
          </>
        )}
      </div>
    </SignInLayout>
  );
}
