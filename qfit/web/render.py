"""Screenshots of published outputs exactly as the viewer sees them, so the agent can check what it made.

One headless Chromium serves the whole site, with its OS sandbox on. It loads the app's own render page with the login cookie and reaches
nothing else: every request that is not to the app is aborted, the frame's included, web sockets go nowhere, and
WebRTC is both removed from every page and barred from sending UDP, with any traffic that escapes routing sent to a
proxy that does not exist."""
import asyncio
import contextlib
import traceback
from collections.abc import Callable
from urllib.parse import urlsplit

from playwright.async_api import Route, WebSocketRoute, async_playwright

from qfit.agent.outputs import Artifact
from qfit.web.guard import COOKIE

UNAVAILABLE = "The renderer is not available on this server."
VIEWPORT = {"width": 1280, "height": 800}
MAX_RENDERS = 2
DRAWN = "body[data-ready='true'], body[data-error]"
DEAD_PROXY = "http://127.0.0.1:9"  # nothing listens on the discard port, so whatever is sent there goes nowhere
NO_UDP = "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"
NO_WEBRTC = ("for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel']) "
             "delete window[name];")


class Renderer:
    def __init__(self, base_url: str, cookie: Callable[[], str], timeout_s: float = 25):
        self.base_url = base_url.rstrip("/")
        self.cookie, self.timeout_s = cookie, timeout_s
        self._slots = asyncio.Semaphore(MAX_RENDERS)
        self._lock = asyncio.Lock()
        self._playwright = self._browser = None

    async def start(self) -> None:
        """Launch Chromium, or launch it again if it has gone away."""
        async with self._lock:
            if self._browser is not None and self._browser.is_connected():
                return
            if self._playwright is None:
                self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                timeout=self.timeout_s * 1000, args=[NO_UDP], chromium_sandbox=True,
                # the later rule wins, so <-loopback> goes first: other loopback ports are proxied, the app goes direct
                proxy={"server": DEAD_PROXY, "bypass": f"<-loopback>,{urlsplit(self.base_url).netloc}"})

    async def close(self) -> None:
        async with self._lock:
            with contextlib.suppress(Exception):
                if self._browser is not None:
                    await self._browser.close()
            with contextlib.suppress(Exception):
                if self._playwright is not None:
                    await self._playwright.stop()
            self._playwright = self._browser = None

    async def _only_the_app(self, route: Route) -> None:
        if route.request.url.startswith(self.base_url + "/"):
            await route.continue_()
        else:
            await route.abort("blockedbyclient")

    async def render(self, session_id: str, artifact: Artifact) -> bytes | str:
        """The output's view at 1280 by 800 as a PNG, or a sentence saying why there is none."""
        async with self._slots:
            try:
                await self.start()
            except Exception:
                traceback.print_exc()
                return UNAVAILABLE
            context = None
            try:
                async with asyncio.timeout(self.timeout_s):
                    context = await self._browser.new_context(viewport=VIEWPORT, reduced_motion="reduce",
                                                              service_workers="block")
                    context.set_default_timeout(0)  # the timeout around the whole render is the one that counts
                    await context.route("**/*", self._only_the_app)
                    await context.route_web_socket("**/*", WebSocketRoute.close)
                    await context.add_init_script(NO_WEBRTC)
                    await context.add_cookies([{"name": COOKIE, "value": self.cookie(), "url": self.base_url,
                                                "httpOnly": True, "sameSite": "Strict"}])
                    page = await context.new_page()
                    await page.goto(f"{self.base_url}/render/{session_id}/{artifact.id}?theme=light")
                    await page.wait_for_selector(DRAWN, state="attached")
                    error = await page.evaluate("document.body.dataset.error")
                    return error if error else await page.screenshot(type="png")
            except TimeoutError:
                return f"The page did not finish drawing within {self.timeout_s:g} seconds."
            except Exception:
                traceback.print_exc()
                return UNAVAILABLE
            finally:
                if context is not None:
                    with contextlib.suppress(Exception):
                        await context.close()
