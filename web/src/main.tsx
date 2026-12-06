import "@fontsource-variable/archivo/wdth.css";
import "@fontsource-variable/source-serif-4/opsz.css";
import "@fontsource-variable/jetbrains-mono";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/type.css";
import { lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { call } from "./api";
import { FAILED, site } from "./copy";
import { Close } from "./ui/glyphs";
import { Login } from "./ui/Login";

try {
  const theme = localStorage.getItem("theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  // storage can be blocked; the light theme stands
}

const root = createRoot(document.getElementById("root")!);
const path = location.pathname;
const session = path.match(/^\/s\/([^/]+)\/?$/);
const render = path.match(/^\/render\/([^/]+)\/([^/]+)\/?$/);

if (path === "/login") root.render(<Login />);
else if (render) {
  // the server's screenshot of one output; loaded only here, so the session pages do not carry it
  const RenderView = lazy(() => import("./session/RenderView").then((m) => ({ default: m.RenderView })));
  document.documentElement.dataset.theme = new URLSearchParams(location.search).get("theme") === "dark" ? "dark" : "light";
  root.render(
    <Suspense>
      <RenderView session={decodeURIComponent(render[1])} artifact={decodeURIComponent(render[2])} />
    </Suspense>,
  );
} else
  call("/api/config").then(async (r) => {
    if (!r.ok && r.status === 401) return; // on its way to the login page
    const config: { live_enabled?: boolean; who?: string } | undefined = r.ok ? await r.res.json().catch(() => undefined) : undefined;
    if (typeof config?.live_enabled !== "boolean") {
      // the answer cannot be read, so nothing is guessed
      root.render(
        <main style={{ display: "grid", justifyItems: "start", gap: "var(--s3)", maxWidth: 560, margin: "0 auto", padding: "var(--s8) var(--s4)" }}>
          <p className="error t-body" role="alert">
            <Close />
            <strong>{FAILED}</strong>
            <span>{site.CONFIG_FAILED}</span>
          </p>
          <button type="button" className="btn small quiet" onClick={() => location.reload()}>
            {site.RETRY}
          </button>
        </main>,
      );
      return;
    }
    const Session = lazy(() => import("./session/Shell").then((m) => ({ default: m.SessionPage })));
    const Home = lazy(() => import("./session/Home").then((m) => ({ default: m.HomePage })));
    const ownKey = config.who === "own-key";
    root.render(
      <Suspense>{session ? <Session id={decodeURIComponent(session[1])} ownKey={ownKey} /> : <Home liveEnabled={!!config.live_enabled} ownKey={ownKey} />}</Suspense>,
    );
  });
