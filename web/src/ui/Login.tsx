import { useState, type ReactNode } from "react";
import { postJson } from "../api";
import { loginCopy as c, site } from "../copy";
import { forgetRefusedKey, keyHint, readKey, refusedField, saveKey } from "../ownKey";
import { Close } from "./glyphs";
import s from "./Login.module.css";

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

/**
 * A login form's request: the refusal, or nothing when it opened. The busy state shows only after 200 ms, and then for
 * at least 400 ms, so it never flickers.
 */
function useLogin(url: string) {
  const [busy, setBusy] = useState(false);
  const [showBusy, setShowBusy] = useState(false);
  const [refusal, setRefusal] = useState<{ status: number; detail: string }>();

  const refuse = (r: { status: number; detail: string }) => {
    setBusy(false);
    setShowBusy(false);
    setRefusal(r);
    return r;
  };
  const submit = async (body: unknown) => {
    setBusy(true);
    setRefusal(undefined);
    let shownAt = 0;
    const timer = setTimeout(() => {
      shownAt = performance.now();
      setShowBusy(true);
    }, 200);
    const r = await postJson(url, body);
    clearTimeout(timer);
    if (shownAt) await wait(Math.max(0, 400 - (performance.now() - shownAt)));
    return r.ok ? undefined : refuse({ status: r.status, detail: r.detail });
  };
  return { busy, showBusy, refusal, submit, refuse };
}

function Refused({ id, children }: { id: string; children: string }) {
  return (
    <p id={id} className="error t-small" role="alert">
      <Close />
      <strong>{c.refused}</strong>
      <span>{children}</span>
    </p>
  );
}

function Submit({ login, label, busyLabel, ready, primary }: { login: ReturnType<typeof useLogin>; label: string; busyLabel: string; ready: boolean; primary: boolean }) {
  return (
    <button type="submit" className={primary ? "btn primary" : "btn"} disabled={login.busy || !ready} aria-busy={login.busy || undefined}>
      {login.showBusy ? (
        <>
          <span className="live-dot" aria-hidden="true" />
          {busyLabel}
        </>
      ) : (
        label
      )}
    </button>
  );
}

/** The passcode form, under whatever heads it: the site's title, or its own beside the key form. */
function PasscodeForm({ onOpen, open, primary, children }: { onOpen: () => void; open: string; primary: boolean; children: ReactNode }) {
  const [passcode, setPasscode] = useState("");
  const login = useLogin("/api/login");
  return (
    <form
      className={s.form}
      onSubmit={async (e) => {
        e.preventDefault();
        if (!login.busy && passcode && !(await login.submit({ passcode }))) onOpen();
      }}
    >
      {children}
      <label className={`${s.label} t-small`} htmlFor="passcode">
        {c.label}
      </label>
      <input
        id="passcode"
        className={s.input}
        type="password"
        autoComplete="current-password"
        autoFocus={primary}
        value={passcode}
        aria-invalid={login.refusal ? true : undefined}
        aria-describedby={login.refusal ? "passcode-refusal" : undefined}
        onChange={(e) => setPasscode(e.target.value)}
      />
      {login.refusal ? <Refused id="passcode-refusal">{login.refusal.detail}</Refused> : null}
      <Submit login={login} label={open} busyLabel={c.opening} ready={!!passcode} primary={primary} />
    </form>
  );
}

/**
 * The access code and the person's Anthropic key. A key kept from an earlier sign in shows as its hint, so after the
 * cookie runs out only the code is typed again: Anthropic shows a key once, so asking for it again would mean a new one.
 */
function KeyForm({ onOpen }: { onOpen: () => void }) {
  const k = c.site.key;
  const [first] = useState(readKey);
  const [stored, setStored] = useState(first);
  const [code, setCode] = useState("");
  const [key, setKey] = useState("");
  const login = useLogin("/api/login/key");
  const apiKey = stored ?? key.trim();
  const refused = refusedField(login.refusal);
  const describe = (field: string) =>
    login.refusal ? { "aria-invalid": refused === field || undefined, "aria-describedby": "key-refusal" } : {};

  return (
    <form
      className={s.form}
      onSubmit={async (e) => {
        e.preventDefault();
        if (login.busy || !code || !apiKey) return;
        const refusal = await login.submit({ access_code: code, api_key: apiKey });
        // a stored key that stopped working gives way to an empty key field, focused as it mounts
        if (refusal) {
          if (forgetRefusedKey(refusal, stored)) setStored(undefined);
        } else if (saveKey(apiKey)) onOpen();
        else login.refuse({ status: 0, detail: k.blocked });
      }}
    >
      <h2 className="t-title">{k.title}</h2>
      <p className={`${s.lede} t-small`}>{k.lede}</p>
      <label className={`${s.label} t-small`} htmlFor="access-code">
        {k.code}
      </label>
      <input
        id="access-code"
        className={s.input}
        type="password"
        autoComplete="off"
        autoFocus
        value={code}
        {...describe("code")}
        onChange={(e) => setCode(e.target.value)}
      />
      {stored ? (
        <>
          <span className={`${s.label} t-small`}>{k.label}</span>
          <span className={s.stored}>
            <span className="num">{keyHint(stored)}</span>
            <button type="button" className={s.link} onClick={() => setStored(undefined)}>
              {k.other}
            </button>
          </span>
        </>
      ) : (
        <>
          <label className={`${s.label} t-small`} htmlFor="api-key">
            {k.label}
          </label>
          <input
            id="api-key"
            className={s.input}
            type="password"
            autoComplete="off"
            spellCheck={false}
            autoFocus={!!first}
            value={key}
            {...describe("key")}
            onChange={(e) => setKey(e.target.value)}
          />
        </>
      )}
      {login.refusal ? <Refused id="key-refusal">{login.refusal.detail}</Refused> : null}
      <Submit login={login} label={k.open} busyLabel={k.opening} ready={!!code && !!apiKey} primary />
      <p className={`${s.note} t-caption`}>{k.note}</p>
    </form>
  );
}

/** The login page. It shows before /api/config is asked, so the server marks <html> with whether the own-key door is on. */
export function Login({ onOpen = () => location.assign("/") }: { onOpen?: () => void }) {
  const door = document.documentElement.dataset.ownKey === "on";
  const g = c.site;
  const heading = (
    <hgroup className={s.heading}>
      <p className={`${s.eyebrow} t-small`}>{g.eyebrow}</p>
      <h1 className="t-heading">{g.title}</h1>
    </hgroup>
  );

  return (
    <div className={door ? `${s.page} ${s.wide}` : s.page}>
      <main className={s.main}>
        {door ? (
          <>
            {heading}
            <div className={s.doors}>
              <KeyForm onOpen={onOpen} />
              <PasscodeForm onOpen={onOpen} open={g.passcode.open} primary={false}>
                <h2 className="t-title">{g.passcode.title}</h2>
                <p className={`${s.lede} t-small`}>{g.passcode.lede}</p>
              </PasscodeForm>
            </div>
          </>
        ) : (
          <PasscodeForm onOpen={onOpen} open={c.open} primary>
            {heading}
            <p className={`${s.lede} t-body`}>{c.lede}</p>
          </PasscodeForm>
        )}
      </main>
      <footer className={`${s.foot} t-caption`}>{site.BUILT_ON}</footer>
    </div>
  );
}
