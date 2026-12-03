import srsLogo from "./assets/srs-logo.png";
import React, { useState } from "react";
import { api } from "./api";
import { signInProblems } from "./domain";
import "./login.css";

export function BrandMark({ size = 40 }) {
  return (
    <span className="brand-mark" style={{ width: size, height: size }} aria-hidden="true">
      <svg viewBox="0 0 24 24" width={size * 0.6} height={size * 0.6} fill="none" stroke="#fff" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M4 17l5-5 4 4 7-8" />
        <path d="M15 8h5v5" />
      </svg>
    </span>
  );
}

// Log in. There is no sign up: the Admin creates every account (Users page) and the new user gets an email with a link
// to set their own password (SetPassword.jsx). Forgot password? emails a reset link. The backend checks the password (bcrypt) and returns a login token.
// destination: the record a link opened while signed out ("lead"): after signing in, SalesTrack goes straight to it.
// sessionExpired: true (the usual words) or why the last session ended (signed out after inactivity, password changed).
export default function Login({ onLogin, sessionExpired = false, destination = null }) {
  const [values, setValues] = useState({ email: "", password: "" });
  const [error, setError] = useState("");
  const [problems, setProblems] = useState({}); // per field: "Enter your email address."
  const [busy, setBusy] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [forgot, setForgot] = useState(false);
  const set = (name) => (e) => {
    setValues((v) => ({ ...v, [name]: e.target.value }));
    setProblems((p) => ({ ...p, [name]: undefined })); // typing clears that field's message
  };

  const startForgotPassword = () => {
    const emailProblem = signInProblems({ email: values.email, password: "x" }).email;
    if (emailProblem) {
      setProblems((p) => ({ ...p, email: emailProblem }));
      document.getElementById("signin-email")?.focus();
      return;
    }
    setForgot(true);
  };

  const submit = async (event) => {
    event.preventDefault();
    setError("");
    const found = signInProblems(values);
    setProblems(found);
    if (found.email || found.password) {
      document.getElementById(found.email ? "signin-email" : "signin-password")?.focus();
      return;
    }
    setBusy(true);
    try {
      const { user, token, session } = await api.login(values.email, values.password);
      onLogin(user, token, session);
    } catch (err) {
      // a wrong password: the friendly words, and the API's warning before the 3rd attempt pauses signing in. A pause
      // (429) says when to try again, as the API wrote it.
      const wrong = /^wrong email or password\.?\s*/i;
      setError(
        wrong.test(err.message)
          ? `Please check your username and password. ${err.message.replace(wrong, "") || "If you still can't log in, contact your administrator."}`
          : err.message,
      );
    } finally {
      setBusy(false);
    }
  };

  if (forgot) return <SignInLayout><ForgotPassword initialEmail={values.email} onBack={() => setForgot(false)} /></SignInLayout>;

  return (
    <SignInLayout>
          <div className="signin-card">
            <h2 id="signin-title">Sign in</h2>
            <p className="signin-intro">Enter your credentials to access the portal</p>
            {destination && <p className="signin-destination" role="status">Sign in to open the {destination} from your link. You&apos;ll go straight to it.</p>}
            <form className="signin-form" onSubmit={submit} aria-busy={busy} noValidate>
              {(error || sessionExpired) && <div id="signin-error" className="signin-error" role="alert">{error || (typeof sessionExpired === "string" ? sessionExpired : "Your session expired. Please sign in again.")}</div>}
              <div className="signin-control">
                <label htmlFor="signin-email">Email address</label>
                <div className={`signin-field${problems.email ? " invalid" : ""}`}><LoginIcon name="mail"/><input id="signin-email" name="email" type="email" placeholder="you@company.com" autoComplete="username" value={values.email} onChange={set("email")} required disabled={busy} aria-invalid={problems.email ? true : undefined} aria-describedby={[problems.email && "signin-email-problem", error && "signin-error"].filter(Boolean).join(" ") || undefined}/></div>
                {problems.email && <p id="signin-email-problem" className="signin-field-problem">{problems.email}</p>}
              </div>
              <div className="signin-control">
                <div className="signin-label-row"><label htmlFor="signin-password">Password</label><button type="button" className="signin-forgot" onClick={startForgotPassword}>Forgot password?</button></div>
                <div className={`signin-field${problems.password ? " invalid" : ""}`}><LoginIcon name="lock"/><input id="signin-password" name="password" type={showPassword ? "text" : "password"} placeholder="Enter your password" autoComplete="current-password" value={values.password} onChange={set("password")} required disabled={busy} aria-invalid={problems.password ? true : undefined} aria-describedby={[problems.password && "signin-password-problem", error && "signin-error"].filter(Boolean).join(" ") || undefined}/><button className="signin-visibility" type="button" aria-label={showPassword ? "Hide password" : "Show password"} aria-pressed={showPassword} onClick={() => setShowPassword(v => !v)}><LoginIcon name={showPassword ? "eye" : "eyeOff"}/></button></div>
                {problems.password && <p id="signin-password-problem" className="signin-field-problem">{problems.password}</p>}
              </div>
              <button className="signin-submit" type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
            </form>
          </div>
    </SignInLayout>
  );
}

// The sign-in page's frame (the SalesTrack story on the left, the panel on the right) around a card: Sign in, Forgot
// password, or Set your password (SetPassword.jsx).
export function SignInLayout({ children }) {
  return (
    <main className="signin-page">
      <section className="signin-story" aria-label="About SalesTrack">
        <div className="signin-brand"><BrandMark size={44}/><span>SalesTrack</span></div>
        <div className="signin-overview">
          <p className="signin-eyebrow">YOUR SALES WORKSPACE, CONNECTED</p>
          <h1>Smarter sales.{" "}<br/>Stronger relationships.</h1>
          <p className="signin-summary">Bring your team, customers, and opportunities together in one place.</p>
        </div>
        <div className="signin-pipeline" aria-label="Sales pipeline: Leads, Relationships, Opportunities, Closed deals">
          <div className="signin-pipeline-hub"><BrandMark size={44}/></div>
          <div className="signin-pipeline-stages">
            {[['person', 'Leads'], ['people', 'Relationships'], ['chart', 'Opportunities'], ['check', 'Closed deals']].map(([icon, label], index) => (
              <div className={`signin-stage signin-stage-${index}`} key={label}><span><LoginIcon name={icon}/></span><p>{label}</p></div>
            ))}
          </div>
        </div>
        <p className="signin-description">Your CRM portal — manage leads, build your pipeline, and keep every customer conversation moving forward.</p>
        <div className="signin-features">
          {[
            ['person', 'Lead management', 'Capture leads and keep the next step in sight.'],
            ['chart', 'Pipeline visibility', 'Track opportunities from first contact to close.'],
            ['calendar', 'Team productivity', 'Stay on top of tasks, follow-ups, and activities.'],
          ].map(([icon, title, text]) => <article className="signin-feature" key={title}><span className="signin-feature-icon"><LoginIcon name={icon}/></span><h2>{title}</h2><p>{text}</p></article>)}
        </div>
        <div className="signin-story-footer"><span><LoginIcon name="people"/>Connected teams</span><span><LoginIcon name="chart"/>Clearer pipelines</span><span><LoginIcon name="check"/>Better follow-through</span></div>
      </section>
      <section className="signin-panel" aria-labelledby="signin-title">
        <div className="signin-corner-logo">
          <img className="signin-srs-logo" src={srsLogo} alt="SRS Consulting Inc" />
        </div>
        <div className="signin-content">
          {children}
          <p className="signin-help">Contact your administrator if you need access to SalesTrack.</p>
          <p className="signin-account-note"><LoginIcon name="lock"/>Access with your administrator-provided account</p>
        </div>
        <footer className="signin-copyright">© {new Date().getFullYear()} SalesTrack. All rights reserved.</footer>
      </section>
    </main>
  );
}


// Forgot password: emails a one-time reset link to the account's registered address. The answer is the same whether or
// not the email has an account (the API never says which).
function ForgotPassword({ initialEmail = "", onBack }) {
  const [email, setEmail] = useState(initialEmail);
  const [problem, setProblem] = useState("");
  const [error, setError] = useState("");
  const [sent, setSent] = useState("");
  const [busy, setBusy] = useState(false);
  const signInAddress = initialEmail.trim().toLowerCase();
  const lockToSignInAddress = !signInProblems({ email: signInAddress, password: "x" }).email;
  const submit = async (event) => {
    event.preventDefault();
    setError("");
    if (lockToSignInAddress && email.trim().toLowerCase() !== signInAddress) {
      setProblem("Use the same email address you entered on the sign-in page.");
      document.getElementById("forgot-email")?.focus();
      return;
    }
    const found = signInProblems({ email, password: "x" }).email;
    setProblem(found || "");
    if (found) return document.getElementById("forgot-email")?.focus();
    setBusy(true);
    try {
      setSent((await api.forgotPassword(email)).message);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="signin-card">
      <h2 id="signin-title">Reset your password</h2>
      {sent ? (
        <>
          <p className="signin-password-help" role="status">{sent}</p>
          <p className="signin-intro">A reset link works once and expires in 1 hour. If nothing arrives, check the address and your spam folder, wait a minute and try again, or contact your administrator.</p>
          <button className="signin-submit" type="button" onClick={onBack}>Back to sign in</button>
        </>
      ) : (
        <>
          <p className="signin-intro">{lockToSignInAddress ? "This reset is for the email address you entered on the sign-in page. To reset a different account, go back and enter that account's email first." : "Enter the email address you sign in with. If it belongs to an active account, a reset link is emailed to that account's registered address."}</p>
          <form className="signin-form" onSubmit={submit} aria-busy={busy} noValidate>
            {error && <div id="forgot-error" className="signin-error" role="alert">{error}</div>}
            <div className="signin-control">
              <label htmlFor="forgot-email">Email address</label>
              <div className={`signin-field${problem ? " invalid" : ""}`}><LoginIcon name="mail"/><input id="forgot-email" type="email" placeholder="you@company.com" autoComplete="username" value={email} onChange={(e) => (setEmail(e.target.value), setProblem(""))} required disabled={busy} readOnly={lockToSignInAddress} autoFocus aria-invalid={problem ? true : undefined} aria-describedby={problem ? "forgot-email-problem" : undefined}/></div>
              {problem && <p id="forgot-email-problem" className="signin-field-problem">{problem}</p>}
            </div>
            <button className="signin-submit" type="submit" disabled={busy}>{busy ? "Sending…" : "Email me a reset link"}</button>
            <button className="signin-forgot signin-back" type="button" onClick={onBack} disabled={busy}>Back to sign in</button>
          </form>
        </>
      )}
    </div>
  );
}

export function LoginIcon({ name }) {
  const paths = {
    person: <><circle cx="12" cy="7" r="4"/><path d="M5 21v-2a7 7 0 0 1 14 0v2"/></>,
    people: <><circle cx="9" cy="7" r="3"/><path d="M3 21v-3a6 6 0 0 1 12 0v3m2-17a3 3 0 0 1 0 6m1 4a5 5 0 0 1 3 5v2"/></>,
    chart: <><path d="M4 3v18h17M9 16v-5m5 5V7m5 9V4"/></>,
    check: <><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></>,
    calendar: <><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 11h18m-13 5h2m4 0h2"/></>,
    mail: <><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 6 9 7 9-7"/></>,
    lock: <><rect x="4" y="10" width="16" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></>,
    eye: <><path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></>,
    eyeOff: <><path d="m3 3 18 18M10 5a13 13 0 0 1 2 0c6 0 10 7 10 7a19 19 0 0 1-3 4M6 6a23 23 0 0 0-4 6s4 7 10 7a13 13 0 0 0 5-1m-7-8a3 3 0 0 0 4 4"/></>,
  };
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>;
}
