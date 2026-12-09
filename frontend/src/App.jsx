import AssistantPage from "./AssistantPage";
import CampaignsPage, { CampaignProgressPopups } from "./CampaignsPage";
import React, { useEffect, useState } from "react";
import { api, setToken } from "./api";
import { senderClosing } from "./domain";
import { EmailComposer } from "./Email";
import OutreachAgent from "./OutreachAgent";
import { batchOf, recordOf } from "./recordDrafts";
import IdleSignOut from "./IdleSession.jsx";
import { clearActivityClock, idleNotice, idleState, lastActivityTime, startActivityClock } from "./idleSession";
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
import ManageAccess, { ChangePassword, ProfilePage } from "./UsersPage";
import ActivityLogPage from "./ActivityLogPage";
import { ACTIVITY_LOG_PATH, canSeeActivityLog, OLD_ACTIVITY_ROUTES } from "./activityLog.js";
import { can, canManageAccess } from "./permissions";
import { Icon } from "./ui";
import { useWorkspace } from "./useWorkspace";

const SESSION_KEY = "crm-session";
const SCOPE_KEY = "crm-home-scope";
const SIGNED_OUT_KEY = "crm-signed-out"; // why this browser last signed out, for the other tabs' sign-in page

const storage = () => {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
};
const remember = (key, value) => {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    /* storage unavailable */
  }
};

// The login (user + token + the inactivity setting) is remembered in this browser until Log Out, the automatic
// sign-out after inactivity (IdleSession.jsx), or until the server ends the session (expired, password changed...).
// Every tab of the browser shares it: signing out in one signs out all.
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

// On opening the app: a saved login whose inactivity time ran out while the browser was closed or asleep is signed out
// before anything loads (the server ends it too), and the sign-in page says why. The address is kept.
function openingState() {
  const session = loadSession();
  if (session && idleState(Date.now(), lastActivityTime(storage()) ?? Date.now(), session.policy).phase === "expired") {
    api.logout("idle").catch(() => {});
    saveSession(null);
    clearActivityClock(storage());
    return { session: null, notice: idleNotice(session.policy) };
  }
  return { session, notice: false };
}

export default function App() {
  const [opening] = useState(openingState);
  const [session, setSession] = useState(opening.session);
  const [sessionExpired, setSessionExpired] = useState(opening.notice);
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
    // the backend said the login is no longer valid (expired, signed out after inactivity, password changed, signed out
    // in another browser, the user was deactivated): its reason, or the usual words
    const onExpired = (event) => {
      const reason = event.detail && event.detail !== "Please log in again" ? event.detail : true;
      setSessionExpired(reason);
      clearActivityClock(storage());
      update(null);
    };
    addEventListener("crm-logout", onExpired);
    return () => removeEventListener("crm-logout", onExpired);
  }, []);
  useEffect(() => {
    // another tab of this browser signed in or out: this tab follows (one login per browser)
    const onStorage = (event) => {
      if (event.key !== SESSION_KEY && event.key !== null) return;
      const next = loadSession(); // sets this tab's token when there is a login
      if (!next) {
        setToken("");
        let why = null;
        try {
          why = localStorage.getItem(SIGNED_OUT_KEY);
        } catch {
          /* ignore */
        }
        setSessionExpired(why && why !== "logout" ? why : false); // the automatic sign-out's words, or none
      }
      setSession((current) => (next?.token === current?.token ? current : next));
    };
    addEventListener("storage", onStorage);
    return () => removeEventListener("storage", onStorage);
  }, []);
  // Log Out, Sign out now and the automatic sign-out: the server ends the session first (its token stops working in
  // every tab and anywhere it was copied), then this browser forgets it and the other tabs follow. After the automatic
  // sign-out the address stays, so signing in continues where the person was; Log Out starts the next person at Home.
  const signOut = (reason, { keepAddress = reason === "idle" } = {}) => {
    api.logout(reason === "idle" ? "idle" : "logout").catch(() => {});
    remember(SIGNED_OUT_KEY, reason === "idle" ? idleNotice(session?.policy) : "logout");
    clearActivityClock(storage());
    try {
      sessionStorage.removeItem("crm-campaign-watch"); // the progress pop-ups of the person who signed out
    } catch {
      /* ignore */
    }
    setSessionExpired(reason === "idle" ? idleNotice(session?.policy) : false);
    if (!keepAddress) window.location.hash = "/";
    update(null);
  };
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
        onLogin={(user, token, policy) => {
          setSessionExpired(false);
          remember(SIGNED_OUT_KEY, null);
          startActivityClock(storage()); // the inactivity clock starts at sign-in
          update({ user, token, policy });
        }}
      />
    );
  return (
    <>
      <Workspace
        key={session.user.id}
        user={session.user}
        onLogout={() => signOut("logout")}
        onSwitchAccount={() => signOut("logout", { keepAddress: true })} // the same link opens after the next sign-in
        onUserChanged={(user) => update({ ...session, user })}
      />
      {/* the warning after inactivity and the automatic sign-out (gone, with its listeners and timers, once signed out) */}
      <IdleSignOut key={session.token} policy={session.policy} onSignOut={(reason) => signOut(reason)} />
    </>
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
  const [outreachOpen, setOutreachOpen] = useState(false);
  const [outreachRecords, setOutreachRecords] = useState(null); // leads or opportunities whose stage emails the agent writes
  const [passwordOpen, setPasswordOpen] = useState(false);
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
      setOutreachOpen(false);
      setOutreachRecords(null);
      window.scrollTo(0, 0);
    };
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);
  // older Activity Log addresses (it used to be a Manage Access tab): bookmarks open the Activity Log page
  useEffect(() => {
    if (OLD_ACTIVITY_ROUTES.includes(section)) window.location.replace(`#${ACTIVITY_LOG_PATH}`);
  }, [section]);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(""), 4000);
    return () => clearTimeout(t);
  }, [toast]);
  useEffect(() => {
    const titles = { home: "Home", leads: "Leads", opportunities: "Opportunities", tasks: "Tasks", accounts: "Accounts", contacts: "Contacts", campaigns: "Email Campaigns", users: "Manage Access", permissions: "Manage Access", "activity-log": "Activity Log", assistant: "AI Assistant", profile: "My Profile" };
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
  // Leads and opportunities (one Email button, or { records } from the Send emails action) open the Outreach Agent,
  // which writes the email for each record's stage to review and send by SMTP. Contacts and accounts keep the composer.
  const openEmail = (target) => {
    const picked = target.records || (["lead_id", "opportunity_id"].includes(target.field) ? [recordOf(target)] : null);
    if (picked) {
      const { records, dropped } = batchOf(picked);
      if (dropped) notify(`The Outreach Agent drafts ${records.length} emails at a time. The other ${dropped} were left out: send them next.`);
      if (records.length) {
        setOutreachRecords(records);
        setOutreachOpen(true);
      }
      return;
    }
    openComposer(target);
  };
  const openComposer = (target) =>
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
  else if (["users", "permissions"].includes(section) && canManageAccess(user))
    page = <ManageAccess tab={section === "users" ? "people" : section} user={user} data={data} reload={reload} notify={notify} onSelfChanged={onUserChanged} />;
  else if (section === "activity-log" && canSeeActivityLog(user)) page = <ActivityLogPage key={route} user={user} />;
  else if (section === "activity-log")
    page = (
      <div className="page">
        <section className="card pad" role="alert">
          <h2>Activity Log</h2>
          <p>Only the Admin and Managers can see the Activity Log.</p>
          <a href="#/">Back to Home</a>
        </section>
      </div>
    );
  else if (section === "profile")
    page = (
      <ProfilePage
        key={user.id}
        user={user}
        notify={notify}
        openPassword={() => setPasswordOpen(true)}
        onSaved={(updated) => {
          onUserChanged(updated);
          reload().catch(() => {});
        }}
      />
    );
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
      {!outreachOpen && (
        <button className="outreach-fab" aria-label="Open Outreach Agent" onClick={() => { setOutreachRecords(null); setOutreachOpen(true); }}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M20 4H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h4v3.5l4.5-3.5H20a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2z" />
            <path d="M7 9.5h10M7 13h6" />
          </svg>
          <span className="outreach-fab-label" aria-hidden="true">Outreach Agent</span>
        </button>
      )}
      <OutreachAgent
        open={outreachOpen}
        onClose={() => { setOutreachOpen(false); setOutreachRecords(null); }}
        records={outreachRecords}
        onBackToChat={() => setOutreachRecords(null)}
        onEmailSent={() => setEmailVersion((v) => v + 1)}
        lead={section === "leads" && id ? data.leads.find((item) => String(item.id) === String(id)) || null : null}
        user={user}
      />
      {saving && (
        <div className="saving" role="status">
          Saving…
        </div>
      )}
      {passwordOpen && <ChangePassword close={() => setPasswordOpen(false)} notify={notify} />}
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
