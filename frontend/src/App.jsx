import AssistantPage from "./AssistantPage";
import CampaignsPage, { CampaignProgressPopups } from "./CampaignsPage";
import React, { useEffect, useState } from "react";
import { api, setToken } from "./api";
import { senderClosing } from "./domain";
import { EmailComposer } from "./Email";
import Header, { Sidebar } from "./Header";
import ListView from "./ListView";
import { linkDestination } from "./linkAccess";
import Login from "./Login";
import SetPassword from "./SetPassword";
import { passwordLinkToken } from "./domain";
import Modal from "./Modal";
import RecordPage, { RecordUnavailable } from "./RecordPage";
import { AccountPage, ContactPage } from "./RelatedPages";
import SellerHome from "./SellerHome";
import { loadPeriod, savePeriod } from "./homePeriod";
import TasksPage from "./TasksPage";
import TransferRequestsPage from "./TransferRequests";
import AnalyticsPage from "./Analytics";
import ManageAccess, { ChangePassword, MyProfile } from "./UsersPage";
import { can, canManageAccess } from "./permissions";
import { Icon } from "./ui";
import { useWorkspace } from "./useWorkspace";

const SESSION_KEY = "crm-session";
const SCOPE_KEY = "crm-home-scope";

// The login (user + token) is remembered in this browser until Log Out or until the token expires.
function loadSession() {
  try {
    localStorage.removeItem("crm-user"); // older versions saved the user without a token
    const session = JSON.parse(localStorage.getItem(SESSION_KEY));
    if (session?.user && session?.token) {
      setToken(session.token);
      return session;
    }
  } catch {
    /* storage unavailable */
  }
  return null;
}
function saveSession(session) {
  setToken(session?.token);
  try {
    if (session) localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    else localStorage.removeItem(SESSION_KEY);
  } catch {
    /* storage unavailable: stay logged in for this tab only */
  }
}

const readRoute = () => location.hash.slice(1) || "/";

// SalesTrack's server didn't answer (no network, timed out, a gateway page instead of the API): a connection problem,
// never reported as "no access". The alert above it says what happened and offers Reload data.
function Unreachable() {
  return (
    <div className="page">
      <section className="card pad">
        <h2>Can&apos;t reach the server</h2>
        <p>SalesTrack&apos;s server didn&apos;t answer. Check your connection, then select Reload data.</p>
      </section>
    </div>
  );
}

export default function App() {
  const [session, setSession] = useState(loadSession);
  const [sessionExpired, setSessionExpired] = useState(false);
  // re-read the address when it changes, so a password link (#/set-password/...) opens and closes its page
  const [, setAddress] = useState(readRoute);
  useEffect(() => {
    const onHash = () => setAddress(readRoute());
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);
  const update = (next) => {
    saveSession(next);
    setSession(next);
  };
  useEffect(() => {
    // the backend said the login is no longer valid (expired, or the user was deactivated)
    const onExpired = () => {
      setSessionExpired(true);
      update(null);
    };
    addEventListener("crm-logout", onExpired);
    return () => removeEventListener("crm-logout", onExpired);
  }, []);
  useEffect(() => {
    // pick up role / name changes the Admin made since this browser logged in
    if (!session) return;
    api
      .me()
      .then((me) => {
        const changed = ["role", "full_name", "team_access"].some((k) => me[k] !== session.user[k]) ||
          (me.permissions || []).join() !== (session.user.permissions || []).join();
        if (changed) update({ ...session, user: me });
      })
      .catch(() => {});
  }, [session?.token]);
  // Signing in continues to the page in the address bar: the record a link (an assignment email's "Open in
  // SalesTrack") opened while signed out, or the page whose session expired. Log Out starts the next person at Home.
  // a "Set your password" / reset link from an email opens its own page, signed in or not
  const passwordToken = passwordLinkToken(readRoute());
  if (passwordToken)
    return (
      <SetPassword
        token={passwordToken}
        onDone={() => {
          window.location.hash = "/";
          update(null); // sign in again with the new password
        }}
      />
    );
  if (!session)
    return (
      <Login
        sessionExpired={sessionExpired}
        destination={linkDestination(readRoute())}
        onLogin={(user, token) => {
          setSessionExpired(false);
          update({ user, token });
        }}
      />
    );
  return (
    <Workspace
      key={session.user.id}
      user={session.user}
      onLogout={() => {
        window.location.hash = "/";
        update(null);
      }}
      onSwitchAccount={() => update(null)} // signs out here only; the same link opens after the next sign-in
      onUserChanged={(user) => update({ ...session, user })}
    />
  );
}

function Workspace({ user, onLogout, onSwitchAccount, onUserChanged }) {
  const [route, setRoute] = useState(readRoute);
  const [path, query = ""] = route.split("?");
  const section = path.split("/")[1] || "home";
  const id = path.split("/")[2];
  // Home: "team" (everyone's records, the default) or "mine"; remembered in this browser
  const teamDashboard = can(user, "view_team_dashboard");
  const [savedScope, setHomeScopeState] = useState(() => {
    try {
      return localStorage.getItem(SCOPE_KEY) === "mine" ? "mine" : "team";
    } catch {
      return "team";
    }
  });
  const isAdmin = user.role === "Admin";
  const homeScope = isAdmin ? "team" : teamDashboard ? savedScope : "mine";
  const setHomeScope = (value) => {
    setHomeScopeState(value);
    try {
      localStorage.setItem(SCOPE_KEY, value);
    } catch {
      /* ignore */
    }
  };
  // Home's period selector (remembered in this browser)
  const [homePeriod, setHomePeriodState] = useState(loadPeriod);
  const setHomePeriod = (value) => {
    setHomePeriodState(value);
    savePeriod(value);
  };
  const { data, run, error, offline, recordProblem, loading, saving, reload, hasLoaded } = useWorkspace(section, id, user.id, homeScope, homePeriod);
  // the record of this route didn't load though the server answered (no access, not found, another error)
  const unavailable = recordProblem && recordProblem.collection === section && String(recordProblem.id) === String(id) ? recordProblem : null;
  const [modal, setModal] = useState(null);
  const [toast, setToast] = useState("");
  const [composer, setComposer] = useState(null);
  const [passwordOpen, setPasswordOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [emailVersion, setEmailVersion] = useState(0);
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem("crm-nav-collapsed") === "1";
    } catch {
      return false;
    }
  });
  const setNav = (value) => {
    setCollapsed(value);
    try {
      localStorage.setItem("crm-nav-collapsed", value ? "1" : "0");
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    const onHash = () => {
      setRoute(readRoute());
      window.scrollTo(0, 0);
    };
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(""), 4000);
    return () => clearTimeout(t);
  }, [toast]);
  useEffect(() => {
    const titles = { home: "Home", leads: "Leads", opportunities: "Opportunities", tasks: "Tasks", accounts: "Accounts", contacts: "Contacts", campaigns: "Email Campaigns", users: "Manage Access", permissions: "Manage Access", activity: "Manage Access", assistant: "AI Assistant" };
    document.title = `${titles[section] || "SalesTrack"} | SalesTrack`;
  }, [section]);

  const notify = (message) => setToast(message);
  const openLead = (record = null) => setModal({ type: "lead", record });
  const openTask = (relatedId = "", relatedType = relatedId ? "leads" : "general") =>
    setModal({ type: "task", relatedId, relatedType });
  const openNew = (type, defaults) => (type === "task" ? openTask() : setModal({ type, record: null, defaults }));
  const toggleTask = async (taskId) => {
    try {
      await run("completeTask", taskId);
      notify("Task marked as complete.");
    } catch (err) {
      notify(err.message);
    }
  };
  // Email composer: target = { type, field, id, name, email, firstName, noEmail }. The closing is "Best regards," and
  // the sender's name only (no role or email address), as the AI drafts end too.
  const openEmail = (target) =>
    setComposer({
      ...target,
      greeting: `Hi ${target.firstName || ""},\n\n\n\n${senderClosing(user.full_name)}`.replace("Hi ,", "Hello,"),
    });
  const convert = (leadId) => setModal({ type: "convert", record: data.leads.find((lead) => lead.id === leadId) });

  let page;
  if (section === "home") page = (
      <SellerHome
        data={data}
        user={user}
        toggleTask={toggleTask}
        openTask={openTask}
        scope={homeScope}
        setScope={setHomeScope}
        period={homePeriod}
        setPeriod={setHomePeriod}
        teamDashboard={teamDashboard && !isAdmin}
      />
    );
  else if (["leads", "opportunities"].includes(section))
    page = id ? (
      unavailable ? (
        <RecordUnavailable
          collection={section}
          problem={unavailable}
          user={user}
          onSwitchAccount={onSwitchAccount}
          onRetry={() => reload().catch(() => {})}
        />
      ) : offline && !data[section].some((x) => x.id === id) ? (
        // a record that couldn't be fetched because the server didn't answer: not "doesn't exist or no access"
        <Unreachable />
      ) : (
        <RecordPage
          key={section + id}
          collection={section}
          item={data[section].find((x) => x.id === id)}
          data={data}
          user={user}
          openLead={openLead}
          openTask={openTask}
          toggleTask={toggleTask}
          convert={convert}
          setModal={setModal}
          openEmail={openEmail}
          emailVersion={emailVersion}
          reload={reload}
        />
      )
    ) : (
      <ListView
        key={route}
        collection={section}
        data={data}
        user={user}
        openNew={openNew}
        setModal={setModal}
        query={query}
        notify={notify}
        reload={reload}
        openTask={openTask}
        openEmail={openEmail}
      />
    );
  else if (section === "accounts")
    page = id ? (
      <AccountPage id={id} data={data} user={user} openNew={openNew} emailVersion={emailVersion} />
    ) : (
      <ListView key={route} collection="accounts" data={data} user={user} openNew={openNew} setModal={setModal} query={query} />
    );
  else if (section === "contacts")
    page = id ? (
      <ContactPage id={id} data={data} openTask={openTask} openEmail={openEmail} emailVersion={emailVersion} />
    ) : (
      <ListView key={route} collection="contacts" data={data} user={user} openNew={openNew} setModal={setModal} query={query} />
    );
  else if (["users", "permissions", "activity", "team-activity"].includes(section) && canManageAccess(user))
    page = <ManageAccess tab={section === "users" ? "people" : section} user={user} data={data} reload={reload} notify={notify} onSelfChanged={onUserChanged} />;
  else if (section === "assistant") page = <AssistantPage user={user} reload={reload} />;
  else if (section === "transfer-requests") page = <TransferRequestsPage key={query} user={user} reload={reload} query={query} />;
  else if (section === "analytics") page = <AnalyticsPage user={user} query={query} />;
  else if (section === "campaigns") page = <CampaignsPage key={id || "list"} id={id} user={user} data={data} notify={notify} />;
  else if (section === "tasks")
    page = (
      <TasksPage key={route} data={data} user={user} toggleTask={toggleTask} openTask={openTask} setModal={setModal} query={query} reload={reload} notify={notify} />
    );
  else
    page = (
      <div className="page">
        <section className="card pad">
          <h2>Page not found</h2>
          <a href="#/">Back to Home</a>
        </section>
      </div>
    );

  return (
    <div className={`app ${collapsed ? "nav-collapsed" : ""}`}>
      <Header
        section={section}
        user={user}
        data={data}
        onLogout={onLogout}
        openNew={openNew}
        run={run}
        notify={notify}
        reload={reload}
        openPassword={() => setPasswordOpen(true)}
        openProfile={() => setProfileOpen(true)}
        toggleSidebar={() => setNav(!collapsed)}
        navCollapsed={collapsed}
      />
      <Sidebar section={section} data={data} user={user} collapsed={collapsed} />
      <main className="app-main">
        {error && (
          <div className="alert" role="alert">
            <Icon name="warn" size={16} />
            <span>{error}</span>
            <button className="sf-button small" onClick={() => reload().catch(() => {})}>
              Reload data
            </button>
          </div>
        )}
        {loading && !hasLoaded ? (
          <div className="spinner-wrap" role="status">
            <span className="spinner" />
            Loading…
          </div>
        ) : !hasLoaded ? (
          // nothing loaded yet: "Can't reach the server" only when the server didn't answer; an answer that was an
          // error (the alert above says which) is not a connection problem
          offline ? (
            <Unreachable />
          ) : (
            <div className="page">
              <section className="card pad">
                <h2>This page couldn&apos;t be loaded</h2>
                <p>The server answered with an error (above). Select Reload data to try again.</p>
              </section>
            </div>
          )
        ) : (
          page
        )}
      </main>
      {saving && (
        <div className="saving" role="status">
          Saving…
        </div>
      )}
      {passwordOpen && <ChangePassword close={() => setPasswordOpen(false)} notify={notify} />}
      {profileOpen && (
        <MyProfile
          user={user}
          close={() => setProfileOpen(false)}
          notify={notify}
          onSaved={(updated) => {
            onUserChanged(updated);
            reload().catch(() => {});
          }}
        />
      )}
      {modal && <Modal modal={modal} close={() => setModal(null)} data={data} run={run} notify={notify} user={user} />}
      {composer && (
        <EmailComposer
          target={composer}
          user={user}
          onClose={() => setComposer(null)}
          onSent={(email) => {
            setComposer(null);
            setEmailVersion((v) => v + 1);
            notify(
              email.status === "Sent"
                ? `Email "${email.subject}" was sent to ${email.to_address}.`
                : ["Gmail", "Outlook"].includes(email.status)
                  ? `Email saved on the record. Finish sending it in ${email.status}.`
                  : `Email saved but not sent: ${email.error}`,
            );
          }}
        />
      )}
      {/* bulk emails being sent: Sent / Queued / Failed, refreshed while you work */}
      <CampaignProgressPopups />
      {toast && (
        <div className="toast" role="status">
          <Icon name="check" size={16} />
          <span>{toast}</span>
          <button aria-label="Close" onClick={() => setToast("")}>
            <Icon name="close" size={14} />
          </button>
        </div>
      )}
    </div>
  );
}
