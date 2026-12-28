/**
 * Phase 1 sidecar — tier-1 style unit tests (no Photon, no network).
 *
 * `src/index.ts` exports its three pure pieces (HTTP handler, inbound payload
 * builder, Flask forwarder) and only boots the Spectrum stream under
 * `import.meta.main`, so importing it here has no side effects.
 */
import { describe, expect, spyOn, test } from "bun:test";
import {
  buildInbound,
  createHandler,
  forwardInbound,
  last4,
  logId,
  clearTypingInBackground,
  createArrivalTyping,
  createDmCache,
  pickLayout,
  resolveEmoji,
  EFFECTS,
  ownTextTarget,
  sendWithEffect,
  groupIds,
  MAX_PICTURES,
  type Deps,
} from "./index.ts";
import { edit, text } from "spectrum-ts";
import { effect } from "spectrum-ts/providers/imessage";

const SECRET = "devsecret";

function deps(overrides: Partial<Deps> = {}): Deps & { calls: unknown[][] } {
  const calls: unknown[][] = [];
  return {
    secret: SECRET,
    connected: () => true,
    send: async (phone, body, replyTo, effectName) => {
      calls.push(effectName ? ["send", phone, body, replyTo, effectName] : replyTo ? ["send", phone, body, replyTo] : ["send", phone, body]);
      return { provider_message_id: "photon-msg-1", effect: effectName };
    },
    react: async (phone, messageId, emoji) => {
      calls.push(["react", phone, messageId, emoji]);
      return { provider_message_id: "photon-react-1" };
    },
    shareContactCard: async (phone) => {
      calls.push(["contact", phone]);
    },
    typing: async (phone, state) => {
      calls.push(["typing", phone, state]);
    },
    read: async (phone, messageId) => {
      calls.push(["read", phone, messageId]);
    },
    sendCard: async (phone, url, live, layout) => {
      calls.push(layout ? ["sendCard", phone, url, live, layout] : ["sendCard", phone, url, live]);
      return { provider_message_id: "photon-card-1",
               card_session: { id: "photon-card-1", miniAppCardSession: { chatGuid: "c", messageGuid: "m", sessionId: "s", targetMessageGuid: "t" }, space: { id: "sp", type: "dm", phone } } };
    },
    updateCard: async (phone, cardSession, url, live, layout) => {
      calls.push(layout || live !== undefined ? ["updateCard", phone, cardSession.id, url, live, layout] : ["updateCard", phone, cardSession.id, url]);
    },
    sendAttachment: async (phone, bytes, name, mimeType) => {
      calls.push(["sendAttachment", phone, bytes.length, name, mimeType]);
      return { provider_message_id: "photon-att-1" };
    },
    sendAttachments: async (phone, files) => {
      calls.push(["sendAttachments", phone, files.map((f) => [f.bytes.length, f.name, f.mimeType])]);
      return { provider_message_id: "photon-grp-1", item_ids: files.map((_, i) => `p:${i}/photon-grp-1`) };
    },
    editText: async (phone, messageId, body) => {
      calls.push(["editText", phone, messageId, body]);
    },
    sendPoll: async (phone, title, options) => {
      calls.push(["sendPoll", phone, title, options]);
      return { provider_message_id: "photon-poll-1" };
    },
    ...overrides,
    calls,
  };
}

function req(path: string, init: RequestInit & { secret?: string | null } = {}) {
  const { secret = SECRET, ...rest } = init;
  const headers = new Headers(rest.headers);
  if (secret !== null) headers.set("X-Internal-Secret", secret);
  if (rest.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  return new Request(`http://sidecar${path}`, { ...rest, headers });
}

// ─── auth ────────────────────────────────────────────────────────────────────

describe("auth", () => {
  test("every route 401s without the shared secret", async () => {
    const h = createHandler(deps());
    for (const [m, p] of [["GET", "/health"], ["POST", "/send"], ["POST", "/contact-card"], ["POST", "/typing"], ["POST", "/react"], ["POST", "/read"], ["POST", "/send-attachment"], ["POST", "/send-attachments"], ["POST", "/poll"], ["POST", "/edit"]] as const) {
      const res = await h(req(p, { method: m, secret: null, body: m === "POST" ? "{}" : undefined }));
      expect(res.status).toBe(401);
      expect(await res.json()).toEqual({ ok: false, error: "unauthorized" });
    }
  });

  test("wrong secret is also 401", async () => {
    const res = await createHandler(deps())(req("/health", { secret: "nope" }));
    expect(res.status).toBe(401);
  });
});

// ─── /health ─────────────────────────────────────────────────────────────────

describe("GET /health", () => {
  test("200 when the Spectrum stream is connected", async () => {
    const res = await createHandler(deps())(req("/health"));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, lines: true, connected: true });
  });

  test("503 when not connected — a sidecar that can't send is not healthy", async () => {
    const res = await createHandler(deps({ connected: () => false }))(req("/health"));
    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({ ok: false, lines: false, connected: false });
  });
});

// ─── /send ───────────────────────────────────────────────────────────────────

describe("POST /send", () => {
  test("happy path returns the provider message id", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/send", {
      method: "POST", body: JSON.stringify({ phone: "+12094205037", text: "sidecar says hi" }),
    }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, provider_message_id: "photon-msg-1" });
    expect(d.calls).toEqual([["send", "+12094205037", "sidecar says hi"]]);
  });

  test("provider throw → 502 with the error text, never swallowed", async () => {
    const d = deps({ send: async () => { throw new Error("Target not allowed for this project"); } });
    const res = await createHandler(d)(req("/send", {
      method: "POST", body: JSON.stringify({ phone: "+15550001111", text: "x" }),
    }));
    expect(res.status).toBe(502);
    const body = (await res.json()) as { ok: boolean; error: string };
    expect(body.ok).toBe(false);
    expect(body.error).toContain("Target not allowed");
  });

  test("missing phone/text → 400", async () => {
    const h = createHandler(deps());
    for (const body of ["{}", JSON.stringify({ phone: "+1555" }), JSON.stringify({ text: "x" }), "not json"]) {
      const res = await h(req("/send", { method: "POST", body }));
      expect(res.status).toBe(400);
    }
  });

  test("503 when the stream is down — Flask's failover treats any non-2xx as failed", async () => {
    const d = deps({ connected: () => false });
    const res = await createHandler(d)(req("/send", {
      method: "POST", body: JSON.stringify({ phone: "+15550001111", text: "x" }),
    }));
    expect(res.status).toBe(503);
    expect(d.calls).toEqual([]);
  });
});

// ─── /contact-card ───────────────────────────────────────────────────────────

describe("POST /contact-card", () => {
  test("200 on success, 502 on throw (best-effort, but honest)", async () => {
    const ok = deps();
    let res = await createHandler(ok)(req("/contact-card", {
      method: "POST", body: JSON.stringify({ phone: "+15550001111" }),
    }));
    expect(res.status).toBe(200);
    expect(ok.calls).toEqual([["contact", "+15550001111"]]);

    const bad = deps({ shareContactCard: async () => { throw new Error("nope"); } });
    res = await createHandler(bad)(req("/contact-card", {
      method: "POST", body: JSON.stringify({ phone: "+15550001111" }),
    }));
    expect(res.status).toBe(502);
  });

  test("unknown route → 404", async () => {
    const res = await createHandler(deps())(req("/nope"));
    expect(res.status).toBe(404);
  });
});

// ─── inbound payload builder ─────────────────────────────────────────────────

function fakeMessage(over: Record<string, unknown> = {}) {
  return {
    id: "msg-guid-1",
    platform: "imessage",
    direction: "inbound",
    timestamp: new Date("2026-09-10T12:00:00Z"),
    sender: { id: "+12094205037", address: "+12094205037", service: "iMessage" },
    content: { type: "text", text: "hey coach" },
    ...over,
  } as never;
}
const fakeSpace = { id: "any;-;+12094205037", type: "dm", phone: "+15102646604" } as never;

// ─── POST /typing ────────────────────────────────────────────────────────────

describe("POST /typing", () => {
  test("start shows the bubble in the DM and is the default state", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/typing", { method: "POST", body: JSON.stringify({ phone: "+12094205037" }) }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, state: "start" });
    expect(d.calls).toEqual([["typing", "+12094205037", "start"]]);
  });

  test("stop clears it", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/typing", { method: "POST", body: JSON.stringify({ phone: "+12094205037", state: "stop" }) }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, state: "stop" });
    expect(d.calls).toEqual([["typing", "+12094205037", "stop"]]);
  });

  test("400 on a missing phone or an unknown state — and nothing is sent", async () => {
    const d = deps();
    for (const body of ["{}", JSON.stringify({ state: "start" }), JSON.stringify({ phone: "+1", state: "pause" }), "not json"]) {
      const res = await createHandler(d)(req("/typing", { method: "POST", body }));
      expect(res.status).toBe(400);
    }
    expect(d.calls).toEqual([]);
  });

  test("503 while the stream is down, 502 when the provider rejects", async () => {
    const down = deps({ connected: () => false });
    expect((await createHandler(down)(req("/typing", { method: "POST", body: JSON.stringify({ phone: "+1" }) }))).status).toBe(503);
    const bad = deps({ typing: async () => { throw new Error("Target not allowed"); } });
    const res = await createHandler(bad)(req("/typing", { method: "POST", body: JSON.stringify({ phone: "+1" }) }));
    expect(res.status).toBe(502);
    expect(((await res.json()) as { ok: boolean }).ok).toBe(false);
  });
});

// ─── POST /react + threaded /send ────────────────────────────────────────────

describe("POST /react", () => {
  test("tapback by name on a stored message id", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/react", { method: "POST", body: JSON.stringify({ phone: "+12094205037", message_id: "spc-msg-abc", emoji: "laugh" }) }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, provider_message_id: "photon-react-1" });
    expect(d.calls).toEqual([["react", "+12094205037", "spc-msg-abc", "laugh"]]);
  });

  test("tapback names resolve to the six iMessage tapbacks; anything else is a raw emoji", () => {
    expect(resolveEmoji("love")).toBe("❤️");
    expect(resolveEmoji("LIKE ")).toBe("👍");
    expect(resolveEmoji("laugh")).toBe("😂");
    expect(resolveEmoji("emphasize")).toBe("‼️");
    expect(resolveEmoji("question")).toBe("❓");
    expect(resolveEmoji("dislike")).toBe("👎");
    expect(resolveEmoji("🔥")).toBe("🔥");
  });

  test("400 on missing fields; 503 down; 502 when the message id is unknown", async () => {
    const d = deps();
    for (const body of ["{}", JSON.stringify({ phone: "+1", emoji: "like" }), JSON.stringify({ phone: "+1", message_id: "x" })]) {
      expect((await createHandler(d)(req("/react", { method: "POST", body }))).status).toBe(400);
    }
    expect(d.calls).toEqual([]);
    expect((await createHandler(deps({ connected: () => false }))(req("/react", { method: "POST", body: JSON.stringify({ phone: "+1", message_id: "x", emoji: "like" }) }))).status).toBe(503);
    const bad = deps({ react: async () => { throw new Error("message not found: x"); } });
    const res = await createHandler(bad)(req("/react", { method: "POST", body: JSON.stringify({ phone: "+1", message_id: "x", emoji: "like" }) }));
    expect(res.status).toBe(502);
  });
});

describe("POST /send reply_to", () => {
  test("threads the text onto the given message id", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/send", { method: "POST", body: JSON.stringify({ phone: "+12094205037", text: "yeah 4 days is plenty", reply_to: "spc-msg-days" }) }));
    expect(res.status).toBe(200);
    expect(d.calls).toEqual([["send", "+12094205037", "yeah 4 days is plenty", "spc-msg-days"]]);
  });

  test("no reply_to → plain send, unchanged; a non-string reply_to is 400", async () => {
    const d = deps();
    await createHandler(d)(req("/send", { method: "POST", body: JSON.stringify({ phone: "+1", text: "hi", reply_to: null }) }));
    expect(d.calls).toEqual([["send", "+1", "hi"]]);
    const res = await createHandler(d)(req("/send", { method: "POST", body: JSON.stringify({ phone: "+1", text: "hi", reply_to: 42 }) }));
    expect(res.status).toBe(400);
  });
});

// ─── POST /read ──────────────────────────────────────────────────────────────

describe("POST /read", () => {
  test("marks the DM read up to their message", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/read", { method: "POST", body: JSON.stringify({ phone: "+12094205037", message_id: "spc-msg-1" }) }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true });
    expect(d.calls).toEqual([["read", "+12094205037", "spc-msg-1"]]);
  });

  test("400 on missing fields; 503 down; 502 unknown id", async () => {
    const d = deps();
    for (const body of ["{}", JSON.stringify({ phone: "+1" }), JSON.stringify({ message_id: "x" })]) {
      expect((await createHandler(d)(req("/read", { method: "POST", body }))).status).toBe(400);
    }
    expect(d.calls).toEqual([]);
    expect((await createHandler(deps({ connected: () => false }))(req("/read", { method: "POST", body: JSON.stringify({ phone: "+1", message_id: "x" }) }))).status).toBe(503);
    const bad = deps({ read: async () => { throw new Error("message not found: x"); } });
    expect((await createHandler(bad)(req("/read", { method: "POST", body: JSON.stringify({ phone: "+1", message_id: "x" }) }))).status).toBe(502);
  });
});

describe("buildInbound", () => {
  test("text message → JSON payload, no files", async () => {
    const out = await buildInbound(fakeSpace, fakeMessage());
    expect(out).not.toBeNull();
    expect(out!.files).toEqual([]);
    expect(out!.payload).toEqual({
      phone: "+12094205037",
      text: "hey coach",
      provider_message_id: "msg-guid-1",
      chat_guid: "any;-;+12094205037",
      service: "iMessage",
      line_phone: "+15102646604",
      timestamp: "2026-09-10T12:00:00.000Z",
      attachments: [],
    });
  });

  test("outbound echo is skipped", async () => {
    expect(await buildInbound(fakeSpace, fakeMessage({ direction: "outbound" }))).toBeNull();
  });

  test("non-imessage platform is skipped", async () => {
    expect(await buildInbound(fakeSpace, fakeMessage({ platform: "terminal" }))).toBeNull();
  });

  test("attachment → bytes read once, metadata in payload, empty text", async () => {
    const bytes = Buffer.from([0xff, 0xd8, 0xff, 0xe0]);
    let reads = 0;
    const msg = fakeMessage({
      content: {
        type: "attachment", id: "att-1", name: "IMG_0001.jpeg", mimeType: "image/jpeg", size: 4,
        read: async () => { reads += 1; return bytes; },
      },
    });
    const out = await buildInbound(fakeSpace, msg);
    expect(reads).toBe(1);
    expect(out!.payload.text).toBe("");
    expect(out!.payload.attachments).toEqual([{ name: "IMG_0001.jpeg", mime_type: "image/jpeg", size: 4 }]);
    expect(out!.files).toHaveLength(1);
    expect(out!.files[0]!.name).toBe("IMG_0001.jpeg");
    expect(Buffer.from(out!.files[0]!.bytes).equals(bytes)).toBe(true);
  });

  test("threaded reply unwraps to its inner text", async () => {
    const msg = fakeMessage({ content: { type: "reply", content: { type: "text", text: "yes that one" }, target: {} } });
    const out = await buildInbound(fakeSpace, msg);
    expect(out!.payload.text).toBe("yes that one");
    expect("reply_to" in out!.payload).toBe(false);
  });

  test("a threaded reply says which text it answers, alone or inside a photo + caption bundle", async () => {
    const one = fakeMessage({ content: { type: "reply", content: { type: "text", text: "this one" }, target: { id: "ours-3" } } });
    expect((await buildInbound(fakeSpace, one))!.payload.reply_to).toBe("ours-3");
    const bundle = fakeMessage({
      content: { type: "group", items: [
        { content: { type: "reply", content: { type: "text", text: "and this" }, target: { id: "ours-4" } } },
        { content: { type: "text", text: "ok" } },
      ] },
    });
    const out = await buildInbound(fakeSpace, bundle);
    expect(out!.payload.reply_to).toBe("ours-4");
    expect(out!.payload.text).toBe("and this\nok");
  });

  test("group bundle: a photo sent WITH a caption → one inbound, caption text + the image", async () => {
    const bytes = Buffer.from([0xff, 0xd8, 0xff, 0xe0]);
    let reads = 0;
    const msg = fakeMessage({
      content: {
        type: "group",
        items: [
          { content: { type: "attachment", id: "a1", name: "receipt.jpeg", mimeType: "image/jpeg", size: 4,
                       read: async () => { reads += 1; return bytes; } } },
          { content: { type: "text", text: "Went grocery shopping earlier" } },
        ],
      },
    });
    const out = await buildInbound(fakeSpace, msg);
    expect(out).not.toBeNull();
    expect(reads).toBe(1);
    expect(out!.payload.text).toBe("Went grocery shopping earlier");
    expect(out!.files).toHaveLength(1);
    expect(out!.payload.attachments).toEqual([{ name: "receipt.jpeg", mime_type: "image/jpeg", size: 4 }]);
  });

  test("group bundle: TWO photos at once → one inbound with both attachments, empty text", async () => {
    const b1 = Buffer.from([1, 2]); const b2 = Buffer.from([3, 4, 5]);
    const msg = fakeMessage({
      content: {
        type: "group",
        items: [
          { content: { type: "attachment", id: "a1", name: "bar.jpeg", mimeType: "image/jpeg", read: async () => b1 } },
          { content: { type: "attachment", id: "a2", name: "label.jpeg", mimeType: "image/jpeg", read: async () => b2 } },
        ],
      },
    });
    const out = await buildInbound(fakeSpace, msg);
    expect(out!.payload.text).toBe("");
    expect(out!.files).toHaveLength(2);
    expect(out!.files.map((f) => f.name)).toEqual(["bar.jpeg", "label.jpeg"]);
  });

  test("group bundle with no forwardable items is skipped", async () => {
    const msg = fakeMessage({ content: { type: "group", items: [{ content: { type: "typing" } }] } });
    expect(await buildInbound(fakeSpace, msg)).toBeNull();
    expect(await buildInbound(fakeSpace, fakeMessage({ content: { type: "group", items: [] } }))).toBeNull();
  });

  test("a reaction is forwarded with its emoji and target id (workout tapbacks, Phase 5)", async () => {
    const built = await buildInbound(fakeSpace, fakeMessage({ content: { type: "reaction", emoji: "👍", target: { id: "spc-msg-ex-1" } } }));
    expect(built).not.toBeNull();
    expect(built!.payload.text).toBe("");
    expect(built!.payload.reaction).toEqual({ emoji: "👍", target_id: "spc-msg-ex-1" });
    const noTarget = await buildInbound(fakeSpace, fakeMessage({ content: { type: "reaction", emoji: "👍", target: {} } }));
    expect(noTarget!.payload.reaction).toEqual({ emoji: "👍", target_id: null });
  });

  test("unsupported content (typing, poll) is skipped", async () => {
    expect(await buildInbound(fakeSpace, fakeMessage({ content: { type: "typing", state: "start" } }))).toBeNull();
  });

  test("no sender → skipped (nothing to route on)", async () => {
    expect(await buildInbound(fakeSpace, fakeMessage({ sender: undefined }))).toBeNull();
  });
});

// ─── Flask forwarder ─────────────────────────────────────────────────────────

const payload = {
  phone: "+12094205037", text: "hey", provider_message_id: "m1", chat_guid: "c1",
  service: "iMessage", line_phone: "+15102646604", timestamp: "2026-09-10T12:00:00.000Z", attachments: [],
};

function fakeFetch(statuses: number[]) {
  const seen: Request[] = [];
  const impl = async (input: Request | string | URL, init?: RequestInit) => {
    const r = input instanceof Request ? input : new Request(String(input), init);
    seen.push(r);
    const s = statuses[Math.min(seen.length - 1, statuses.length - 1)]!;
    return new Response(s === 200 ? '{"ok":true}' : "boom", { status: s });
  };
  return { impl: impl as typeof fetch, seen };
}
const cfg = (f: typeof fetch) => ({ flaskUrl: "http://web.railway.internal:8080", secret: SECRET, fetchImpl: f, backoffMs: [0, 0] });

describe("forwardInbound", () => {
  test("JSON POST to /internal/inbound with the shared-secret header", async () => {
    const f = fakeFetch([200]);
    const res = await forwardInbound(payload, [], cfg(f.impl));
    expect(res.status).toBe(200);
    expect(f.seen).toHaveLength(1);
    const r = f.seen[0]!;
    expect(r.url).toBe("http://web.railway.internal:8080/internal/inbound");
    expect(r.method).toBe("POST");
    expect(r.headers.get("X-Internal-Secret")).toBe(SECRET);
    expect(r.headers.get("Content-Type")).toContain("application/json");
    expect(await r.json()).toEqual(payload);
  });

  test("with files → multipart: `payload` JSON field + attachment_N parts", async () => {
    const f = fakeFetch([200]);
    const files = [{ name: "a.jpg", mimeType: "image/jpeg", bytes: Buffer.from([1, 2, 3]) }];
    await forwardInbound({ ...payload, attachments: [{ name: "a.jpg", mime_type: "image/jpeg", size: 3 }] }, files, cfg(f.impl));
    const r = f.seen[0]!;
    expect(r.headers.get("Content-Type")).toContain("multipart/form-data");
    const form = await r.formData();
    expect(JSON.parse(form.get("payload") as string).provider_message_id).toBe("m1");
    const part = form.get("attachment_0") as File;
    expect(part.name).toBe("a.jpg");
    expect(part.type).toBe("image/jpeg");
    expect(Buffer.from(await part.arrayBuffer())).toEqual(Buffer.from([1, 2, 3]));
  });

  test("retries a 5xx then succeeds", async () => {
    const f = fakeFetch([503, 200]);
    const res = await forwardInbound(payload, [], cfg(f.impl));
    expect(res.status).toBe(200);
    expect(f.seen).toHaveLength(2);
  });

  test("gives up after 3 attempts and throws — the caller logs, the stream lives on", async () => {
    const f = fakeFetch([500]);
    await expect(forwardInbound(payload, [], cfg(f.impl))).rejects.toThrow(/500/);
    expect(f.seen).toHaveLength(3);
  });

  test("a 4xx is NOT retried (Flask rejected it deliberately, e.g. 401 wrong secret)", async () => {
    const f = fakeFetch([401]);
    const res = await forwardInbound(payload, [], cfg(f.impl));
    expect(res.status).toBe(401);
    expect(f.seen).toHaveLength(1);
  });
});

test("logId keeps a vote id readable without the voter's number (prod logs carried it, 2026-11-26)", () => {
  const vote = "spc-msg-2b87112d-8424-44f5-9fb1-ff988a772a73:+15105550137:3264EDB4-138E-463A-97DD-CAB2979F5672:selected:1795559855293";
  const out = logId(vote);
  expect(out).not.toContain("5105550137");
  expect(out).toBe("spc-msg-2b87112d-8424-44f5-9fb1-ff988a772a73:…0137:3264EDB4-138E-463A-97DD-CAB2979F5672:selected:1795559855293");
  expect(logId("spc-msg-abc:someone@example.com:OPT-1:deselected:17")).toBe("spc-msg-abc:….com:OPT-1:deselected:17");
  expect(logId("spc-msg-2b87112d-8424-44f5-9fb1-ff988a772a73")).toBe("spc-msg-2b87112d-8424-44f5-9fb1-ff988a772a73");
  expect(logId(undefined)).toBe("");
});

test("last4 masks everything but the tail", () => {
  expect(last4("+12094205037")).toBe("…5037");
  expect(last4("me@example.com")).toBe("….com");
  expect(last4("")).toBe("…");
});


// ─── mini-app cards (workout logger, Phase 0) ────────────────────────────────

describe("POST /send-card", () => {
  test("sends an app card and returns the id + serializable card_session", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/send-card", {
      method: "POST", body: JSON.stringify({ phone: "+12094205037", url: "https://web.example/card/test", live: true }),
    }));
    expect(res.status).toBe(200);
    const body = (await res.json()) as { ok: boolean; provider_message_id: string; card_session: { id: string; miniAppCardSession: unknown } };
    expect(body.ok).toBe(true);
    expect(body.provider_message_id).toBe("photon-card-1");
    expect(body.card_session.id).toBe("photon-card-1");
    expect(body.card_session.miniAppCardSession).toEqual({ chatGuid: "c", messageGuid: "m", sessionId: "s", targetMessageGuid: "t" });
    expect(d.calls).toEqual([["sendCard", "+12094205037", "https://web.example/card/test", true]]);
  });

  test("live defaults to true; live:false is passed through", async () => {
    const d = deps();
    const h = createHandler(d);
    await h(req("/send-card", { method: "POST", body: JSON.stringify({ phone: "+1555", url: "https://x/y" }) }));
    await h(req("/send-card", { method: "POST", body: JSON.stringify({ phone: "+1555", url: "https://x/y", live: false }) }));
    expect(d.calls.map((c) => c[3])).toEqual([true, false]);
  });

  test("400 on a missing phone, a non-http url, or bad json", async () => {
    const h = createHandler(deps());
    for (const body of ["{}", JSON.stringify({ phone: "+1555" }), JSON.stringify({ url: "https://x" }),
                        JSON.stringify({ phone: "+1555", url: "javascript:alert(1)" }), "nope"]) {
      const res = await h(req("/send-card", { method: "POST", body }));
      expect(res.status).toBe(400);
    }
  });

  test("provider throw → 502 with the error text (tier / extension refusals surface verbatim)", async () => {
    const d = deps({ sendCard: async () => { throw new Error("mini apps require the Business plan"); } });
    const res = await createHandler(d)(req("/send-card", {
      method: "POST", body: JSON.stringify({ phone: "+1555", url: "https://x/y", live: true }),
    }));
    expect(res.status).toBe(502);
    expect(((await res.json()) as { error: string }).error).toContain("Business plan");
  });

  test("503 when the stream is down", async () => {
    const res = await createHandler(deps({ connected: () => false }))(req("/send-card", {
      method: "POST", body: JSON.stringify({ phone: "+1555", url: "https://x/y" }),
    }));
    expect(res.status).toBe(503);
  });
});

describe("effects, edits and calendar files", () => {
  const post = (path: string, body: unknown, d = deps()) =>
    createHandler(d)(req(path, { method: "POST", body: JSON.stringify(body) })).then((res) => ({ res, d }));

  test("a known effect goes through and is reported back; an unknown one never costs them the text", async () => {
    const ok = await post("/send", { phone: "+1555", text: "185 for 3!", effect: "confetti" });
    expect(ok.d.calls).toEqual([["send", "+1555", "185 for 3!", undefined, "confetti"]]);
    expect(await ok.res.json()).toEqual({ ok: true, provider_message_id: "photon-msg-1", effect: "confetti" });
    for (const bad of ["glitter", "toString", "", 7]) {
      const r = await post("/send", { phone: "+1555", text: "hi", effect: bad });
      expect(r.res.status).toBe(200);
      expect(r.d.calls).toEqual([["send", "+1555", "hi"]]);
    }
  });

  test("every effect name builds with the real SDK", async () => {
    expect(Object.keys(EFFECTS)).toContain("fireworks");
    for (const id of Object.values(EFFECTS)) expect((await effect("hi", id).build() as { effect: string }).effect).toBe(id);
  });

  test("a refused effect is sent again plain; a maybe-delivered one is not", async () => {
    const seen: (string | undefined)[] = [];
    const out = await sendWithEffect(async (e) => { seen.push(e); if (e) throw new Error("effects not supported"); return "sent"; }, "confetti");
    expect(out).toEqual({ sent: "sent", effect: undefined });
    expect(seen).toEqual(["confetti", undefined]);
    let tries = 0;
    await expect(sendWithEffect(async () => { tries++; throw new Error("dispatch may have completed"); }, "confetti")).rejects.toThrow("may have completed");
    expect(tries).toBe(1);
  });

  test("an edit names the text and its new words; the SDK accepts a target rebuilt from the id", async () => {
    const { res, d } = await post("/edit", { phone: "+1555", message_id: "guid-1", text: "Tomorrow is push." });
    expect(res.status).toBe(200);
    expect(d.calls).toEqual([["editText", "+1555", "guid-1", "Tomorrow is push."]]);
    const built = await edit(text("Tomorrow is push."), ownTextTarget("guid-1")).build() as { type: string; target: { id: string } };
    expect([built.type, built.target.id]).toEqual(["edit", "guid-1"]);
  });

  test("a bad edit is a 400, a refused one (too old) a 502", async () => {
    expect((await post("/edit", { phone: "+1555", message_id: "guid-1" })).res.status).toBe(400);
    const late = await post("/edit", { phone: "+1555", message_id: "guid-1", text: "x" },
      deps({ editText: async () => { throw new Error("message can no longer be edited"); } }));
    expect(late.res.status).toBe(502);
  });

  test("a calendar file is accepted as an attachment", async () => {
    const { res, d } = await post("/send-attachment", { phone: "+1555", name: "finals.ics", mime_type: "text/calendar",
      data_base64: Buffer.from("BEGIN:VCALENDAR").toString("base64") });
    expect(res.status).toBe(200);
    expect(d.calls).toEqual([["sendAttachment", "+1555", 15, "finals.ics", "text/calendar"]]);
  });
});

describe("POST /send-attachment", () => {
  // GIF89a header + a little padding — enough to be "a file", small enough to read.
  const gifB64 = Buffer.from("GIF89a" + "\u0000".repeat(40), "latin1").toString("base64");

  test("decodes the base64, hands the SDK bytes + name + mime, returns the id", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/send-attachment", {
      method: "POST", body: JSON.stringify({ phone: "+12094205037", name: "water-sip.gif", mime_type: "image/gif", data_base64: gifB64 }),
    }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, provider_message_id: "photon-att-1" });
    expect(d.calls).toEqual([["sendAttachment", "+12094205037", 46, "water-sip.gif", "image/gif"]]);
  });

  test("400 on a missing field, a non-image mime, empty bytes, or bad json", async () => {
    const d = deps();
    const h = createHandler(d);
    for (const body of ["{}", "nope",
                        JSON.stringify({ phone: "+1", name: "a.gif", mime_type: "image/gif" }),
                        JSON.stringify({ phone: "+1", name: "a.pdf", mime_type: "application/pdf", data_base64: gifB64 }),
                        JSON.stringify({ phone: "+1", name: "a.gif", mime_type: "image/gif", data_base64: "" }),
                        JSON.stringify({ phone: "+1", name: "a.gif", mime_type: "image/gif", data_base64: "!!!!" })]) {
      const res = await h(req("/send-attachment", { method: "POST", body }));
      expect(res.status).toBe(400);
    }
    expect(d.calls).toEqual([]);
  });

  test("provider throw → 502 with the error text; stream down → 503", async () => {
    const payload = JSON.stringify({ phone: "+1555", name: "a.gif", mime_type: "image/gif", data_base64: gifB64 });
    const boom = await createHandler(deps({ sendAttachment: async () => { throw new Error("Target not allowed for this project"); } }))(
      req("/send-attachment", { method: "POST", body: payload }));
    expect(boom.status).toBe(502);
    expect(((await boom.json()) as { error: string }).error).toContain("Target not allowed");
    const down = await createHandler(deps({ connected: () => false }))(req("/send-attachment", { method: "POST", body: payload }));
    expect(down.status).toBe(503);
  });
});

describe("POST /send-attachments", () => {
  // Several pictures as one message: iMessage shows them as one stack to swipe through (the story-card styles).
  const png = (n: number) => Buffer.from("\u0089PNG" + "\u0000".repeat(n), "latin1").toString("base64");
  const item = (name: string, n = 20, mime = "image/png") => ({ name, mime_type: mime, data_base64: png(n) });

  test("hands the SDK every picture in order and returns the message id with one id per picture", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/send-attachments", {
      method: "POST", body: JSON.stringify({ phone: "+12094205037", items: [item("cued-receipt.png", 20), item("cued-number.png", 21),
                                                                             item("cued-photo.jpg", 22, "image/jpeg")] }),
    }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, provider_message_id: "photon-grp-1",
                                       item_ids: ["p:0/photon-grp-1", "p:1/photon-grp-1", "p:2/photon-grp-1"] });
    expect(d.calls).toEqual([["sendAttachments", "+12094205037", [[24, "cued-receipt.png", "image/png"], [25, "cued-number.png", "image/png"],
                                                                  [26, "cued-photo.jpg", "image/jpeg"]]]]);
  });

  test("400 on one picture, too many, a file that is not a picture, a missing field, empty bytes, or bad json", async () => {
    const d = deps();
    const h = createHandler(d);
    for (const body of ["{}", "nope",
                        JSON.stringify({ phone: "+1", items: [item("a.png")] }),
                        JSON.stringify({ phone: "+1", items: Array.from({ length: MAX_PICTURES + 1 }, (_, i) => item(`a${i}.png`)) }),
                        JSON.stringify({ phone: "+1", items: [item("a.png"), item("b.ics", 20, "text/calendar")] }),
                        JSON.stringify({ phone: "+1", items: [item("a.png"), { name: "b.png", mime_type: "image/png" }] }),
                        JSON.stringify({ phone: "+1", items: [item("a.png"), { name: "b.png", mime_type: "image/png", data_base64: "!!!!" }] }),
                        JSON.stringify({ phone: "+1", items: "a.png" }),
                        JSON.stringify({ items: [item("a.png"), item("b.png")] })]) {
      const res = await h(req("/send-attachments", { method: "POST", body }));
      expect(res.status).toBe(400);
    }
    expect(d.calls).toEqual([]);
  });

  test("provider throw → 502 with the error text; stream down → 503", async () => {
    const payload = JSON.stringify({ phone: "+1555", items: [item("a.png"), item("b.png")] });
    const boom = await createHandler(deps({ sendAttachments: async () => { throw new Error("groups are not supported here"); } }))(
      req("/send-attachments", { method: "POST", body: payload }));
    expect(boom.status).toBe(502);
    expect(((await boom.json()) as { error: string }).error).toContain("groups are not supported");
    const down = await createHandler(deps({ connected: () => false }))(req("/send-attachments", { method: "POST", body: payload }));
    expect(down.status).toBe(503);
  });

  test("groupIds reads the message id and each picture's own id from what the SDK returns", () => {
    const sent = { id: "GUID-1", content: { type: "group", items: [{ id: "p:0/GUID-1" }, { id: "p:1/GUID-1" }, { id: "p:2/GUID-1" }] } };
    expect(groupIds(sent, 3)).toEqual({ provider_message_id: "GUID-1", item_ids: ["p:0/GUID-1", "p:1/GUID-1", "p:2/GUID-1"] });
    // fewer items back than sent, or not a group at all: the missing ids are null, never another picture's
    expect(groupIds({ id: "GUID-2", content: { type: "group", items: [{ id: "p:0/GUID-2" }] } }, 2)).toEqual(
      { provider_message_id: "GUID-2", item_ids: ["p:0/GUID-2", null] });
    expect(groupIds({ id: "GUID-3", content: { type: "attachment" } }, 2)).toEqual({ provider_message_id: "GUID-3", item_ids: [null, null] });
    expect(groupIds(undefined, 2)).toEqual({ provider_message_id: null, item_ids: [null, null] });
  });
});

describe("POST /update-card", () => {
  const cs = { id: "photon-card-1", miniAppCardSession: { chatGuid: "c", messageGuid: "m", sessionId: "s", targetMessageGuid: "t" } };

  test("edits the card in place with the serialized session", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/update-card", {
      method: "POST", body: JSON.stringify({ phone: "+12094205037", card_session: cs, url: "https://web.example/card/test?v=2" }),
    }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true });
    expect(d.calls).toEqual([["updateCard", "+12094205037", "photon-card-1", "https://web.example/card/test?v=2"]]);
  });

  test("400 without a card_session id or a url", async () => {
    const h = createHandler(deps());
    for (const body of [JSON.stringify({ phone: "+1555", url: "https://x" }),
                        JSON.stringify({ phone: "+1555", card_session: {}, url: "https://x" }),
                        JSON.stringify({ phone: "+1555", card_session: cs })]) {
      const res = await h(req("/update-card", { method: "POST", body }));
      expect(res.status).toBe(400);
    }
  });

  test("provider throw → 502 (e.g. session expired after a restart)", async () => {
    const d = deps({ updateCard: async () => { throw new Error("mini app card edits require a miniAppCardSession from the original send"); } });
    const res = await createHandler(d)(req("/update-card", {
      method: "POST", body: JSON.stringify({ phone: "+1555", card_session: { id: "gone" }, url: "https://x/y" }),
    }));
    expect(res.status).toBe(502);
  });
});

describe("card session helpers", () => {
  test("serializeCardSession keeps only what edit() needs; rebuildCardTarget is outbound with the session", async () => {
    const { serializeCardSession, rebuildCardTarget } = await import("./index");
    const sent = { id: "m1", content: { type: "app" }, direction: "outbound", miniAppCardSession: { chatGuid: "c", messageGuid: "m", sessionId: "s", targetMessageGuid: "t" },
                   space: { id: "sp", type: "dm", phone: "+1555", extra: "dropped" }, sender: { id: "agent" } };
    const cs = serializeCardSession(sent)!;
    expect(cs).toEqual({ id: "m1", miniAppCardSession: sent.miniAppCardSession, space: { id: "sp", type: "dm", phone: "+1555" } });
    expect(serializeCardSession(undefined)).toBeNull();
    const t = rebuildCardTarget(cs) as unknown as { id: string; direction: string; miniAppCardSession: unknown; content: unknown };
    expect(t.id).toBe("m1");
    expect(t.direction).toBe("outbound");
    expect(t.miniAppCardSession).toEqual(sent.miniAppCardSession);
    expect(t.content).toBeTruthy();
  });
});


describe("card layout (static preview + overlay)", () => {
  test("/send-card passes a trimmed layout and live:false through", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/send-card", {
      method: "POST", body: JSON.stringify({ phone: "+1555", url: "https://cued.fit/card.html?t=x", live: false,
        layout: { caption: "push · wed", subcaption: "4 sets bench, then the usual", trailingCaption: "0/13", junk: 1, image: "no" } }),
    }));
    expect(res.status).toBe(200);
    expect(d.calls).toEqual([["sendCard", "+1555", "https://cued.fit/card.html?t=x", false,
      { caption: "push · wed", subcaption: "4 sets bench, then the usual", trailingCaption: "0/13" }]]);
  });

  test("/update-card passes layout + live for the in-place caption refresh", async () => {
    const d = deps();
    const cs = { id: "photon-card-1", miniAppCardSession: { chatGuid: "c", messageGuid: "m", sessionId: "s", targetMessageGuid: "t" } };
    const res = await createHandler(d)(req("/update-card", {
      method: "POST", body: JSON.stringify({ phone: "+1555", card_session: cs, url: "https://cued.fit/card.html?t=x&v=2", live: false,
        layout: { caption: "push · wed", trailingCaption: "13/13 · 8,040 lb" } }),
    }));
    expect(res.status).toBe(200);
    expect(d.calls).toEqual([["updateCard", "+1555", "photon-card-1", "https://cued.fit/card.html?t=x&v=2", false,
      { caption: "push · wed", trailingCaption: "13/13 · 8,040 lb" }]]);
  });

  test("pickLayout decodes a base64 image when it comes with an imageTitle", () => {
    const jpeg = Buffer.from([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3]).toString("base64");
    const out = pickLayout({ imageBase64: jpeg, imageTitle: " ", summary: "rsf right now" });
    expect(out?.image).toBeInstanceOf(Uint8Array);
    expect(Array.from(out!.image!)).toEqual([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3]);
    expect(out?.imageTitle).toBe(" ");
    expect(out?.caption).toBeUndefined();
  });

  test("pickLayout drops an image without a title, and a title without an image", () => {
    const jpeg = Buffer.from([0xff, 0xd8, 1]).toString("base64");
    expect(pickLayout({ imageBase64: jpeg, caption: "x" })).toEqual({ caption: "x" });
    expect(pickLayout({ imageTitle: "t", caption: "x" })).toEqual({ caption: "x" });
    expect(pickLayout({ imageBase64: "", imageTitle: "t" })).toBeUndefined();
  });

  test("pickLayout drops non-strings and empty objects", async () => {
    const { pickLayout } = await import("./index");
    expect(pickLayout({ caption: "", summary: 5 })).toBeUndefined();
    expect(pickLayout("x")).toBeUndefined();
    expect(pickLayout({ caption: "a", subcaption: "b" })).toEqual({ caption: "a", subcaption: "b" });
  });
});


describe("GET /location/:phone (series §3.0 experiment b)", () => {
  test("answers 501 with the exact reason — no locations API in this SDK", async () => {
    const res = await createHandler(deps())(req("/location/%2B12094205037"));
    expect(res.status).toBe(501);
    const body = (await res.json()) as { ok: boolean; error: string };
    expect(body.ok).toBe(false);
    expect(body.error).toContain("spectrum-ts 12.8.0");
  });

  test("still behind the secret", async () => {
    const res = await createHandler(deps())(req("/location/%2B1555", { secret: "nope" }));
    expect(res.status).toBe(401);
  });
});

describe("inbound debug log (series §3.0 experiment a)", () => {
  test("an unknown content kind is logged as skipped, not dropped silently", async () => {
    const built = await buildInbound(fakeSpace, fakeMessage({ content: { type: "contact", user: undefined, raw: "BEGIN:VCARD" } }));
    expect(built).toBeNull();
  });
});

// ─── inbound kinds initiative, step 0: learn the wire shape of what we skip ───
// Before forwarding effect / richlink / edit / unsend / voice / poll_option we need
// their REAL shapes (the location pin arrived as `custom`, not what the docs said).
// The skip log carries the field NAMES of the content node — never values, never
// the phone — so prod logs teach us the shape without INBOUND_DEBUG_LOG.

function captureLogs() {
  const lines: Record<string, unknown>[] = [];
  const spy = spyOn(console, "log").mockImplementation((line: unknown) => { lines.push(JSON.parse(String(line))); });
  return { lines, restore: () => spy.mockRestore() };
}

describe("inbound skipped log (step 0)", () => {
  test("names the kind and the content's field names, no values", async () => {
    const cap = captureLogs();
    try {
      const built = await buildInbound(fakeSpace, fakeMessage({
        content: { type: "effect", effect: "slam", content: { type: "text", text: "LEG DAY" } },
      }));
      expect(built).toBeNull();
    } finally { cap.restore(); }
    const skipped = cap.lines.filter((l) => l.msg === "inbound skipped");
    expect(skipped).toHaveLength(1);
    expect(skipped[0]!.type).toBe("effect");
    expect(skipped[0]!.outer_type).toBe("effect");
    expect(skipped[0]!.fields).toEqual(["content", "effect", "type"]);
    expect(skipped[0]!.from).toBe("…5037");
    expect(JSON.stringify(skipped[0])).not.toContain("LEG DAY");
    expect(JSON.stringify(skipped[0])).not.toContain("12094205037");
  });

  test("a skipped kind inside a threaded reply reports both the outer and inner type", async () => {
    const cap = captureLogs();
    try {
      await buildInbound(fakeSpace, fakeMessage({
        content: { type: "reply", target: { id: "ours-1" }, content: { type: "richlink", url: "https://example.com/x" } },
      }));
    } finally { cap.restore(); }
    const skipped = cap.lines.filter((l) => l.msg === "inbound skipped");
    expect(skipped).toHaveLength(1);
    expect(skipped[0]!.outer_type).toBe("reply");
    expect(skipped[0]!.type).toBe("richlink");
    expect(skipped[0]!.fields).toEqual(["type", "url"]);
    expect(JSON.stringify(skipped[0])).not.toContain("example.com");
  });

  test("a group whose items are all skipped kinds lists each item's type", async () => {
    const cap = captureLogs();
    try {
      await buildInbound(fakeSpace, fakeMessage({
        content: { type: "group", items: [
          { content: { type: "poll_option", option: "Pizza", poll: { id: "p1" }, selected: true, title: "Lunch?" } },
          { content: { type: "typing", state: "start" } },
        ] },
      }));
    } finally { cap.restore(); }
    const skipped = cap.lines.filter((l) => l.msg === "inbound skipped");
    expect(skipped).toHaveLength(1);
    expect(skipped[0]!.type).toBe("group");
    expect(skipped[0]!.item_types).toEqual(["poll_option", "typing"]);
    expect(JSON.stringify(skipped[0])).not.toContain("Pizza");
  });

  test("today's forwarded kinds never hit the skip log (regression lock)", async () => {
    const cap = captureLogs();
    try {
      await buildInbound(fakeSpace, fakeMessage());
      await buildInbound(fakeSpace, fakeMessage({ content: { type: "reaction", emoji: "👍", target: { id: "x" } } }));
      await buildInbound(fakeSpace, fakeMessage({ content: { type: "attachment", id: "a", name: "p.jpg", mimeType: "image/jpeg", read: async () => new Uint8Array(2) } }));
    } finally { cap.restore(); }
    expect(cap.lines.filter((l) => l.msg === "inbound skipped")).toHaveLength(0);
  });
});

// ─── inbound retry queue (Photon outage, 2026-09-28) ─────────────────────────

import { createInboundRetryQueue } from "./index.ts";
import { INBOUND_ATTACHMENT_MAX_BYTES, INBOUND_MESSAGE_MAX_BYTES, parseByteLimit } from "./index.ts";

describe("buildInbound skipAttachments", () => {
  test("text-only build never calls read(); the count rides in attachments_unavailable", async () => {
    let reads = 0;
    const msg = fakeMessage({
      content: {
        type: "group",
        items: [
          { content: { type: "text", text: "the meals for today" } },
          { content: { type: "attachment", id: "a1", name: "IMG_1.heic", mimeType: "image/heic", read: async () => { reads += 1; return new Uint8Array(1); } } },
          { content: { type: "attachment", id: "a2", name: "IMG_2.heic", mimeType: "image/heic", read: async () => { reads += 1; return new Uint8Array(1); } } },
        ],
      },
    });
    const out = await buildInbound(fakeSpace, msg, { skipAttachments: true });
    expect(reads).toBe(0);
    expect(out!.files).toHaveLength(0);
    expect(out!.payload.text).toBe("the meals for today");
    expect(out!.payload.attachments).toEqual([]);
    expect(out!.payload.attachments_unavailable).toBe(2);
  });

  test("a normal build has no attachments_unavailable key", async () => {
    const out = await buildInbound(fakeSpace, fakeMessage());
    expect("attachments_unavailable" in out!.payload).toBe(false);
  });
});

describe("buildInbound upload limits", () => {
  // 2026-12-25: nothing bounded what one inbound could make the sidecar and Flask hold in memory.
  const att = (name: string, size: number | undefined, actual: number, reads: string[]) => ({
    content: {
      type: "attachment", id: name, name, mimeType: "application/pdf", ...(size === undefined ? {} : { size }),
      read: async () => { reads.push(name); return new Uint8Array(actual); },
    },
  });
  const group = (...items: unknown[]) => fakeMessage({
    content: { type: "group", items: [{ content: { type: "text", text: "here are my files" } }, ...items] },
  });

  test("an attachment whose declared size is over the limit is never fetched; the words still arrive", async () => {
    const reads: string[] = [];
    const out = await buildInbound(fakeSpace, group(att("small.pdf", 40, 40, reads), att("huge.mov", 5000, 5000, reads)),
      { maxAttachmentBytes: 100, maxMessageBytes: 1000 });
    expect(reads).toEqual(["small.pdf"]);
    expect(out!.files.map((f) => f.name)).toEqual(["small.pdf"]);
    expect(out!.payload.text).toBe("here are my files");
    expect(out!.payload.attachments.map((a) => a.name)).toEqual(["small.pdf"]);
    expect(out!.payload.attachments_unavailable).toBe(1);
  });

  test("no declared size, or an understated one: read once, then dropped when it turns out too big", async () => {
    const reads: string[] = [];
    const out = await buildInbound(fakeSpace, group(att("unsized.bin", undefined, 500, reads), att("liar.bin", 10, 500, reads)),
      { maxAttachmentBytes: 100, maxMessageBytes: 1000 });
    expect(reads).toEqual(["unsized.bin", "liar.bin"]);
    expect(out!.files).toHaveLength(0);
    expect(out!.payload.attachments_unavailable).toBe(2);
  });

  test("one message's attachments together stay under the message limit", async () => {
    const reads: string[] = [];
    const out = await buildInbound(fakeSpace,
      group(att("a.pdf", 60, 60, reads), att("b.pdf", 60, 60, reads), att("c.pdf", 60, 60, reads), att("d.pdf", 20, 20, reads)),
      { maxAttachmentBytes: 100, maxMessageBytes: 150 });
    expect(reads).toEqual(["a.pdf", "b.pdf", "d.pdf"]);     // c would pass 150; d still fits
    expect(out!.files.map((f) => f.name)).toEqual(["a.pdf", "b.pdf", "d.pdf"]);
    expect(out!.payload.attachments_unavailable).toBe(1);
  });

  test("an ordinary photo is untouched by the default limits", async () => {
    const reads: string[] = [];
    const out = await buildInbound(fakeSpace, group(att("IMG_1.heic", 4_000_000, 4_000_000, reads)));
    expect(out!.files).toHaveLength(1);
    expect("attachments_unavailable" in out!.payload).toBe(false);
    expect(INBOUND_ATTACHMENT_MAX_BYTES).toBe(25_000_000);
    expect(INBOUND_MESSAGE_MAX_BYTES).toBe(60_000_000);
  });

  test("the env limits take a positive number and nothing else", () => {
    expect(parseByteLimit("1000", 5)).toBe(1000);
    for (const bad of [undefined, "", "abc", "0", "-3"]) expect(parseByteLimit(bad, 5)).toBe(5);
  });
});

describe("createInboundRetryQueue", () => {
  const upstreamDown = new Error("ConnectionError: [upstream] Service temporarily unavailable. Please retry.");

  function harness(failFor: number, backoffMs = [10, 20, 30]) {
    let clock = 1_000;
    const attempts: { id: string; skip: boolean | undefined }[] = [];
    let n = 0;
    const q = createInboundRetryQueue({
      backoffMs,
      now: () => clock,
      process: async (_space, message, build) => {
        attempts.push({ id: message.id, skip: build.skipAttachments });
        n += 1;
        if (n <= failFor) throw upstreamDown;
      },
    });
    return { q, attempts, advance: (ms: number) => { clock += ms; } };
  }

  test("a parked tick is retried after its backoff and forwarded once Photon answers", async () => {
    const { q, attempts, advance } = harness(1);
    q.push(fakeSpace, fakeMessage({ id: "m1" }), upstreamDown);
    expect(q.size()).toBe(1);

    await q.tick();                       // not due yet
    expect(attempts).toEqual([]);

    advance(10); await q.tick();          // due → fails again → re-armed
    expect(attempts).toEqual([{ id: "m1", skip: false }]);
    expect(q.size()).toBe(1);

    advance(5); await q.tick();           // not due (next backoff is 20ms)
    expect(attempts).toHaveLength(1);

    advance(20); await q.tick();          // Photon back → forwarded with bytes
    expect(attempts).toEqual([{ id: "m1", skip: false }, { id: "m1", skip: false }]);
    expect(q.size()).toBe(0);
  });

  test("the last attempt forwards text-only, then the tick is dropped", async () => {
    const { q, attempts, advance } = harness(2);   // fails on the first two, OK on the third
    q.push(fakeSpace, fakeMessage({ id: "m2" }), upstreamDown);
    advance(10); await q.tick();
    advance(20); await q.tick();
    advance(30); await q.tick();
    expect(attempts.map((a) => a.skip)).toEqual([false, false, true]);
    expect(q.size()).toBe(0);
  });

  test("still failing on the text-only attempt → dropped, not retried forever", async () => {
    const { q, attempts, advance } = harness(99);
    q.push(fakeSpace, fakeMessage({ id: "m3" }), upstreamDown);
    for (const ms of [10, 20, 30, 1000]) { advance(ms); await q.tick(); }
    expect(attempts).toHaveLength(3);
    expect(q.size()).toBe(0);
  });

  test("the same message id is parked once", () => {
    const { q } = harness(0);
    const m = fakeMessage({ id: "dup" });
    q.push(fakeSpace, m, upstreamDown);
    q.push(fakeSpace, m, upstreamDown);
    expect(q.size()).toBe(1);
  });

  test("entries keep their order across users and a tick never throws", async () => {
    const { q, attempts, advance } = harness(0);
    q.push(fakeSpace, fakeMessage({ id: "first" }), upstreamDown);
    q.push(fakeSpace, fakeMessage({ id: "second" }), upstreamDown);
    advance(10);
    await expect(q.tick()).resolves.toBeUndefined();
    expect(attempts.map((a) => a.id)).toEqual(["first", "second"]);
  });
});

// ─── inbound kinds initiative, step 5a: voice memos (honest marker, no transcription) ──
// The pinned provider (@spectrum-ts/imessage 12.8) delivers an iMessage audio message
// as `{ type: "voice", id, name, mimeType: "audio/x-caf", size, read }` — a kind
// `take` returned false for, so every voice memo a user sent was dropped silently.
// Behind INBOUND_EXTRA_KINDS (comma list; unset = today's behaviour) a voice memo
// is forwarded like an attachment — audio/* mime, bytes in attachment_N — plus
// `kinds: ["voice"]` so Flask stores "a voice memo came", not "a picture came".

import { parseExtraKinds } from "./index.ts";

const voiceNode = (over: Record<string, unknown> = {}) => ({
  type: "voice", id: "att-v1", name: "Audio Message.caf", mimeType: "audio/x-caf", size: 6,
  read: async () => new Uint8Array([0x63, 0x61, 0x66, 0x66, 0, 1]), ...over,
});

describe("INBOUND_EXTRA_KINDS parsing", () => {
  test("comma list, trimmed, lowercased, blanks dropped; unset → empty", () => {
    expect([...parseExtraKinds("voice, Richlink ,,")].sort()).toEqual(["richlink", "voice"]);
    expect(parseExtraKinds(undefined).size).toBe(0);
    expect(parseExtraKinds("").size).toBe(0);
  });
});

describe("buildInbound voice (step 5a)", () => {
  test("flag unset → a voice memo is still skipped and shape-logged (today's behaviour)", async () => {
    const cap = captureLogs();
    try {
      expect(await buildInbound(fakeSpace, fakeMessage({ content: voiceNode() }), { extraKinds: new Set() })).toBeNull();
    } finally { cap.restore(); }
    const skipped = cap.lines.filter((l) => l.msg === "inbound skipped");
    expect(skipped).toHaveLength(1);
    expect(skipped[0]!.type).toBe("voice");
  });

  test("flag names voice → forwarded as an audio attachment with kinds:['voice'], empty text", async () => {
    let reads = 0;
    const msg = fakeMessage({ content: voiceNode({ read: async () => { reads += 1; return new Uint8Array([1, 2, 3]); } }) });
    const out = await buildInbound(fakeSpace, msg, { extraKinds: new Set(["voice"]) });
    expect(out).not.toBeNull();
    expect(reads).toBe(1);
    expect(out!.payload.text).toBe("");
    expect(out!.payload.kinds).toEqual(["voice"]);
    expect(out!.payload.attachments).toEqual([{ name: "Audio Message.caf", mime_type: "audio/x-caf", size: 3 }]);
    expect(out!.files).toHaveLength(1);
    expect(out!.files[0]!.mimeType).toBe("audio/x-caf");
    expect(Buffer.from(out!.files[0]!.bytes).equals(Buffer.from([1, 2, 3]))).toBe(true);
  });

  test("a nameless voice node gets a file name from its mime", async () => {
    const out = await buildInbound(fakeSpace, fakeMessage({ content: voiceNode({ name: undefined, mimeType: "audio/mp4" }) }),
                                   { extraKinds: new Set(["voice"]) });
    expect(out!.files[0]!.name).toBe("voice-memo.m4a");
    expect(out!.payload.attachments[0]!.name).toBe("voice-memo.m4a");
  });

  test("group: a voice memo sent with a caption → caption text + the audio, kinds once", async () => {
    const msg = fakeMessage({ content: { type: "group", items: [
      { content: { type: "text", text: "heres my day" } },
      { content: voiceNode() },
    ] } });
    const out = await buildInbound(fakeSpace, msg, { extraKinds: new Set(["voice"]) });
    expect(out!.payload.text).toBe("heres my day");
    expect(out!.payload.kinds).toEqual(["voice"]);
    expect(out!.files.map((f) => f.mimeType)).toEqual(["audio/x-caf"]);
  });

  test("skipAttachments (retry queue's last resort): no read(), counted unavailable, kinds kept", async () => {
    let reads = 0;
    const msg = fakeMessage({ content: voiceNode({ read: async () => { reads += 1; return new Uint8Array(1); } }) });
    const out = await buildInbound(fakeSpace, msg, { extraKinds: new Set(["voice"]), skipAttachments: true });
    expect(reads).toBe(0);
    expect(out!.files).toEqual([]);
    expect(out!.payload.attachments_unavailable).toBe(1);
    expect(out!.payload.kinds).toEqual(["voice"]);
  });

  test("the flag opens ONLY the kinds it names; text/photo payloads carry no kinds field", async () => {
    const extra = new Set(["voice"]);
    expect(await buildInbound(fakeSpace, fakeMessage({ content: { type: "richlink", url: "https://x.y" } }), { extraKinds: extra })).toBeNull();
    const text = await buildInbound(fakeSpace, fakeMessage(), { extraKinds: extra });
    expect("kinds" in text!.payload).toBe(false);
    const photo = await buildInbound(fakeSpace, fakeMessage({ content: { type: "attachment", id: "a", name: "p.jpg", mimeType: "image/jpeg", read: async () => new Uint8Array(2) } }), { extraKinds: extra });
    expect("kinds" in photo!.payload).toBe(false);
  });

  test("default opts read INBOUND_EXTRA_KINDS from the environment", async () => {
    const prev = process.env.INBOUND_EXTRA_KINDS;
    try {
      process.env.INBOUND_EXTRA_KINDS = "voice";
      expect((await buildInbound(fakeSpace, fakeMessage({ content: voiceNode() })))!.payload.kinds).toEqual(["voice"]);
      delete process.env.INBOUND_EXTRA_KINDS;
      expect(await buildInbound(fakeSpace, fakeMessage({ content: voiceNode() }))).toBeNull();
    } finally {
      if (prev === undefined) delete process.env.INBOUND_EXTRA_KINDS; else process.env.INBOUND_EXTRA_KINDS = prev;
    }
  });
});


// ─── inbound kinds initiative, steps 7 + 8: polls ──────────────────────────────
// Outbound: POST /poll → the SDK's poll(title, ...options) into the DM (iMessage polls,
// iOS 26). Inbound: a vote lands as `poll.changed` → `{ type: "poll_option", option,
// poll, selected, title }` whose message id is `${pollMessageGuid}:${sender}:${optionId}:
// ${selected|deselected}:${ms}` — the poll's id is the prefix before `:<sender>:`.

describe("POST /poll", () => {
  const body = { phone: "+12094205037", title: "gym time today?", options: ["4", "5:30", "7", "not today"] };

  test("sends the poll, returns the Photon id", async () => {
    const d = deps();
    const res = await createHandler(d)(req("/poll", { method: "POST", body: JSON.stringify(body) }));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, provider_message_id: "photon-poll-1" });
    expect(d.calls).toEqual([["sendPoll", "+12094205037", "gym time today?", ["4", "5:30", "7", "not today"]]]);
  });

  test("400: missing phone/title, fewer than 2 or more than 6 options, a blank option, bad json", async () => {
    const d = deps();
    const h = createHandler(d);
    for (const b of ["nope", "{}",
                     JSON.stringify({ ...body, title: "" }),
                     JSON.stringify({ ...body, options: ["only one"] }),
                     JSON.stringify({ ...body, options: ["1", "2", "3", "4", "5", "6", "7"] }),
                     JSON.stringify({ ...body, options: ["4", "  "] }),
                     JSON.stringify({ ...body, options: "4,5" })]) {
      const res = await h(req("/poll", { method: "POST", body: b }));
      expect(res.status).toBe(400);
    }
    expect(d.calls).toEqual([]);
  });

  test("options are trimmed; provider throw → 502 with the text; stream down → 503", async () => {
    const d = deps();
    await createHandler(d)(req("/poll", { method: "POST", body: JSON.stringify({ ...body, options: [" 4 ", "7"] }) }));
    expect(d.calls[0]![3]).toEqual(["4", "7"]);
    const boom = await createHandler(deps({ sendPoll: async () => { throw new Error("polls unsupported on this chat"); } }))(
      req("/poll", { method: "POST", body: JSON.stringify(body) }));
    expect(boom.status).toBe(502);
    expect(((await boom.json()) as { error: string }).error).toContain("polls unsupported");
    const down = await createHandler(deps({ connected: () => false }))(req("/poll", { method: "POST", body: JSON.stringify(body) }));
    expect(down.status).toBe(503);
  });
});

// `title` on a poll_option is the OPTION's title (the SDK's superRefine pins title === option.title).
const voteNode = (over: Record<string, unknown> = {}) => ({
  type: "poll_option", option: { title: "5:30" }, selected: true, title: "5:30",
  poll: { type: "poll", title: "gym time today?", options: [{ title: "4" }, { title: "5:30" }, { title: "7" }, { title: "not today" }] },
  ...over,
});
const VOTE_ID = "A1B2-POLL-GUID:+12094205037:opt-2:selected:1763100000000";

describe("buildInbound poll_option (step 7)", () => {
  test("flag unset → a vote is skipped and shape-logged (today's behaviour)", async () => {
    const cap = captureLogs();
    try {
      expect(await buildInbound(fakeSpace, fakeMessage({ id: VOTE_ID, content: voteNode() }), { extraKinds: new Set() })).toBeNull();
    } finally { cap.restore(); }
    expect(cap.lines.filter((l) => l.msg === "inbound skipped").map((l) => l.type)).toEqual(["poll_option"]);
  });

  test("flag names poll_option → a vote is a text inbound naming the pick, plus the structured poll field", async () => {
    const out = await buildInbound(fakeSpace, fakeMessage({ id: VOTE_ID, content: voteNode() }), { extraKinds: new Set(["poll_option"]) });
    expect(out).not.toBeNull();
    expect(out!.payload.text).toBe('[picked "5:30" on the poll "gym time today?"]');
    expect(out!.payload.kinds).toEqual(["poll_option"]);
    expect(out!.payload.poll).toEqual({
      poll_id: "A1B2-POLL-GUID", title: "gym time today?", option: "5:30", selected: true,
      options: ["4", "5:30", "7", "not today"],
    });
    expect(out!.payload.provider_message_id).toBe(VOTE_ID);
    expect(out!.files).toEqual([]);
  });

  test("a deselect is forwarded as such (Flask decides what to do with it)", async () => {
    const out = await buildInbound(fakeSpace, fakeMessage({ id: VOTE_ID.replace("selected", "deselected"), content: voteNode({ selected: false }) }),
                                   { extraKinds: new Set(["poll_option"]) });
    expect(out!.payload.text).toBe('[un-picked "5:30" on the poll "gym time today?"]');
    expect(out!.payload.poll!.selected).toBe(false);
  });

  test("an id that doesn't carry the sender → poll_id null, never a crash", async () => {
    const out = await buildInbound(fakeSpace, fakeMessage({ id: "weird-id", content: voteNode() }), { extraKinds: new Set(["poll_option"]) });
    expect(out!.payload.poll!.poll_id).toBeNull();
  });

  test("a TITLELESS poll (what Photon actually returns) → title \"\", poll_id from pollMessageGuid; Flask fills the title", async () => {
    const node = voteNode({ pollMessageGuid: "A1B2-POLL-GUID",
                            poll: { type: "poll", pollMessageGuid: "A1B2-POLL-GUID", options: [{ title: "4", optionIdentifier: "o1" }, { title: "5:30", optionIdentifier: "o2" }] } });
    const out = await buildInbound(fakeSpace, fakeMessage({ id: "weird-id-without-sender", content: node }), { extraKinds: new Set(["poll_option"]) });
    expect(out!.payload.text).toBe('[picked "5:30" on the poll ""]');
    expect(out!.payload.poll).toEqual({ poll_id: "A1B2-POLL-GUID", title: "", option: "5:30", selected: true, options: ["4", "5:30"] });
  });

  test("the voice flag alone does not open poll_option", async () => {
    expect(await buildInbound(fakeSpace, fakeMessage({ id: VOTE_ID, content: voteNode() }), { extraKinds: new Set(["voice"]) })).toBeNull();
  });
});

// ─── the SDK's app-card builder with a layout we supply ─────────────────────
// spectrum-ts 12.16 takes `layout` as the decoded object and wraps it in its own
// accessor (12.8 wanted the accessor). Passing a function to 12.16 fails the schema
// ("expected object, received function") — every image/static card refused in prod
// 2026-11-14. This builds through the real SDK, so a shape change fails here first.
import { app as sdkAppCard } from "spectrum-ts";

describe("spectrum-ts app() with a supplied layout", () => {
  test("a static layout (caption / subcaption / summary) comes back verbatim, no OG fetch", async () => {
    const layout = { caption: "push · wed", subcaption: "4 sets bench", summary: "today" };
    const built = await sdkAppCard("https://cued.fit/card.html?t=x", { live: false, layout }).build() as unknown as
      { type: string; live?: boolean; layout: () => Promise<unknown>; url: () => Promise<string> };
    expect(built.type).toBe("app");
    expect(built.live).toBe(false);
    expect(await built.layout()).toEqual(layout);
    expect(await built.url()).toBe("https://cued.fit/card.html?t=x");
  });

  test("an image layout (bytes + imageTitle, no caption) is accepted", async () => {
    const layout = pickLayout({ imageBase64: Buffer.from([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3]).toString("base64"),
      imageTitle: "⠀", summary: "rsf right now" })!;
    const built = await sdkAppCard("https://cued.fit/card/stat/rsf?t=x", { live: false, layout }).build() as unknown as
      { layout: () => Promise<{ image?: Uint8Array; imageTitle?: string; caption?: string }> };
    const got = await built.layout();
    expect(got.imageTitle).toBe("⠀");
    expect(got.caption).toBeUndefined();
    expect(Array.from(got.image!)).toEqual([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3]);
  });

  test("the 12.8 shape (an accessor function) is what 12.16 refuses — when the provider reads the layout", async () => {
    const asFn = { live: false, layout: async () => ({ caption: "x" }) } as unknown as Parameters<typeof sdkAppCard>[1];
    const built = await sdkAppCard("https://cued.fit/card.html", asFn).build() as unknown as { layout: () => Promise<unknown> };
    await expect(built.layout()).rejects.toThrow(/expected object, received function/);
  });
});


describe("clearTypingInBackground", () => {
  test("returns at once even when Photon never answers the stop-typing call", async () => {
    let called = 0;
    const dm = { stopTyping: () => { called++; return new Promise<void>(() => {}); } };
    const t0 = performance.now();
    clearTypingInBackground(dm);
    expect(performance.now() - t0).toBeLessThan(50);
    expect(called).toBe(1);
  });

  test("a failed stop-typing call is swallowed, sync or async", async () => {
    clearTypingInBackground({ stopTyping: () => Promise.reject(new Error("photon down")) });
    clearTypingInBackground({ stopTyping: () => { throw new Error("sdk threw"); } });
    await sleepMs(5);   // an unhandled rejection would fail the run here
  });
});

const sleepMs = (ms: number) => new Promise((r) => setTimeout(r, ms));


// ─── typing dots: one Photon call, and from the moment a text arrives (2026-12-17) ──

describe("createDmCache", () => {
  test("opens the DM once per phone and reuses it", async () => {
    const opened: string[] = [];
    const cache = createDmCache(async (phone: string) => { opened.push(phone); return { phone }; });
    const a = cache.get("+12094205037");
    const b = cache.get("+12094205037");
    expect(a.cached).toBe(false);
    expect(b.cached).toBe(true);
    expect(await a.dm).toBe(await b.dm);
    await cache.get("+15105550000").dm;
    expect(opened).toEqual(["+12094205037", "+15105550000"]);
  });

  test("a handle older than the lifetime is opened again", async () => {
    let t = 0; let n = 0;
    const cache = createDmCache(async () => ++n, 1000, () => t);
    expect(await cache.get("+1").dm).toBe(1);
    t = 999; expect(await cache.get("+1").dm).toBe(1);
    t = 1000; expect(await cache.get("+1").dm).toBe(2);
  });

  test("a failed open is not kept, and drop / clear forget", async () => {
    let fail = true; let n = 0;
    const cache = createDmCache(async () => { if (fail) throw new Error("photon down"); return ++n; });
    await expect(cache.get("+1").dm).rejects.toThrow("photon down");
    await Promise.resolve();
    fail = false;
    expect(cache.get("+1").cached).toBe(false);
    expect(await cache.get("+1").dm).toBe(1);
    cache.drop("+1");
    expect(await cache.get("+1").dm).toBe(2);
    cache.clear();
    expect(cache.size()).toBe(0);
  });
});

describe("createArrivalTyping", () => {
  function rig() {
    const calls: string[] = []; const logs: string[] = [];
    const timers: Array<{ fn: () => void; ms: number; cleared: boolean }> = [];
    const space = { startTyping: async () => { calls.push("start"); }, stopTyping: async () => { calls.push("stop"); } };
    const at = createArrivalTyping({
      confirmMs: 6000,
      setTimer: (fn, ms) => { const t = { fn, ms, cleared: false }; timers.push(t); return t; },
      clearTimer: (t) => { (t as { cleared: boolean }).cleared = true; },
      onLog: (msg) => { logs.push(msg); },
    });
    return { at, calls, logs, timers, space };
  }
  const PHONE = "+12094205037";

  test("someone Flask has never answered gets no dots from here", () => {
    const { at, calls, space } = rig();
    expect(at.onInbound(PHONE, "text", space)).toBe(false);
    expect(calls).toEqual([]);
  });

  test("once Flask has asked typing for them, their next text gets dots the moment it arrives", async () => {
    const { at, calls, logs, space } = rig();
    at.confirm(PHONE);
    expect(at.onInbound(PHONE, "text", space)).toBe(true);
    await Promise.resolve(); await Promise.resolve();
    expect(calls).toEqual(["start"]);
    expect(logs).toEqual(["typing on arrival"]);
  });

  test("the read receipt goes out with the dots", async () => {
    const { at, calls, space } = rig();
    at.confirm(PHONE);
    at.onInbound(PHONE, "text", space, async () => { calls.push("read"); });
    await Promise.resolve(); await Promise.resolve();
    expect(calls.sort()).toEqual(["read", "start"]);
  });

  test("a tapback, a read receipt or a poll tap does not start dots", () => {
    const { at, calls, space } = rig();
    at.confirm(PHONE);
    for (const kind of ["reaction", "read", "poll_option", "edit", "unsend"]) expect(at.onInbound(PHONE, kind, space)).toBe(false);
    expect(calls).toEqual([]);
  });

  test("Flask confirming in time keeps the dots up", async () => {
    const { at, calls, timers, space } = rig();
    at.confirm(PHONE);
    at.onInbound(PHONE, "text", space);
    expect(timers.length).toBe(1);
    at.confirm(PHONE);                       // Flask's own /typing start for this text
    expect(timers[0]!.cleared).toBe(true);
    await Promise.resolve();
    expect(calls).toEqual(["start"]);
    expect(at.knows(PHONE)).toBe(true);
  });

  test("if Flask never asks (nobody is going to answer) the dots come down and the phone is forgotten", async () => {
    const { at, calls, logs, timers, space } = rig();
    at.confirm(PHONE);
    at.onInbound(PHONE, "text", space);
    timers[0]!.fn();                         // six seconds pass with no /typing from Flask
    await Promise.resolve(); await Promise.resolve();
    expect(calls).toEqual(["start", "stop"]);
    expect(logs).toContain("typing on arrival unconfirmed");
    expect(at.onInbound(PHONE, "text", space)).toBe(false);
  });

  test("a failing Photon call is logged, never thrown", async () => {
    const { at, logs } = rig();
    at.confirm(PHONE);
    const space = { startTyping: async () => { throw new Error("upstream"); }, stopTyping: async () => undefined };
    expect(at.onInbound(PHONE, "text", space)).toBe(true);
    await Promise.resolve(); await Promise.resolve();
    expect(logs).toEqual(["typing on arrival failed"]);
  });

  test("switched off, nothing starts", () => {
    const calls: string[] = [];
    const at = createArrivalTyping({ enabled: () => false });
    at.confirm(PHONE);
    expect(at.onInbound(PHONE, "text", { startTyping: async () => { calls.push("start"); }, stopTyping: async () => undefined })).toBe(false);
    expect(calls).toEqual([]);
  });
});
