/**
 * spectrum-sidecar — Cued's iMessage pipe (Photon Spectrum Cloud ⇄ Flask).
 *
 *   Photon Cloud ◀─gRPC stream─▶ this process ──JSON/multipart──▶ Flask /internal/inbound
 *                                     ▲
 *                                     └── POST /send {phone,text} ◀── Flask sms.py router
 *
 * Single file by design (handoff v2, Phase 1). The three pure pieces — HTTP
 * handler, inbound payload builder, Flask forwarder — are exported for tests;
 * the Spectrum stream and Bun.serve only start under `import.meta.main`.
 *
 * Discipline (ENGINEERING_PLAYBOOK §I): this process owns transport only. No
 * coaching logic, no state, no retries that could double-send. Errors on the
 * outbound path are surfaced to Flask as non-2xx so its failover + the
 * `delivery_status='failed'` row (the keystone) happen there, never hidden here.
 */

import { Emoji, Spectrum, app as appCard, attachment, edit, group, poll, reaction, reply, text, type Message, type Space } from "spectrum-ts";
import { effect as withEffect, imessage } from "spectrum-ts/providers/imessage";

// ─── small helpers ───────────────────────────────────────────────────────────

/** Log-safe handle: never a full phone/email in logs. */
export function last4(handle: string): string {
  return "…" + handle.slice(-4);
}

/** A message id safe to log. A poll vote's id embeds the voter's handle — a full number or an
 * email (`<poll id>:<sender>:<option uuid>:selected:<ms>`) — and the stream-tick line logs every
 * inbound id (found 2026-11-26 in prod logs). The sender segment keeps its last 4, like
 * `last4`; every other id passes through untouched. */
export function logId(id: unknown): string {
  const s = String(id ?? "");
  const m = /^([^:]+):(.+):([^:]+:(?:selected|deselected):\d+)$/.exec(s);
  return m ? `${m[1]}:${last4(m[2]!)}:${m[3]}` : s;
}

function log(level: "info" | "warn" | "error", msg: string, extra: Record<string, unknown> = {}) {
  const line = JSON.stringify({ t: new Date().toISOString(), level, msg, ...extra });
  (level === "error" ? console.error : level === "warn" ? console.warn : console.log)(line);
}

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Clear "typing…" after a send WITHOUT waiting for it. iMessage clears the bubble itself when
 *  a message lands, so this is only the belt — and awaiting it put a second Photon round trip in
 *  front of every bubble: measured 2026-12-13, each bubble took ~1.85s to send and the bubbles
 *  of one reply landed ~5.2s apart. Never throws, never rejects unhandled. */
export function clearTypingInBackground(dm: { stopTyping: () => Promise<unknown> }): void {
  try {
    void dm.stopTyping().catch(() => undefined);
  } catch {
    // a synchronous throw from the SDK: the bubble already went, nothing to undo
  }
}

// ─── Typing dots: fast, and from the moment a text arrives (2026-12-17) ──────
// Measured 12-13 → 12-17: every /typing request opened the DM again first (two Photon
// lookups) and then asked for the dots — three round trips, 1.5–2.8s. Flask's 2s timeout
// gave up on 30% of them, though every one of the 195 "timeouts" did complete here
// (median 2.2s, max 3.8s). And the request only left Flask after its own inbound pass,
// so the dots showed a median 2.4s after the text reached us.
//
// Two pieces:
//   createDmCache      the DM for a phone is opened once and reused, so typing (and the
//                      read receipt) is one Photon call, not three.
//   createArrivalTyping  the dots go up HERE the moment a text arrives, on the Space the
//                      text came in on, without waiting for Flask. Only for phones Flask
//                      has asked typing for before (it only asks when a reply is coming),
//                      and Flask must ask again within `confirmMs` — it does so on every
//                      text it will answer — or the dots are taken down and the phone is
//                      forgotten. So a text nobody answers shows dots for a few seconds
//                      at most, once.

/** DM handles by phone. `open` is called once per phone per `ttlMs`; a failed open is not
 *  kept. `drop` after a call on a cached handle fails, `clear` on reconnect. */
export function createDmCache<T>(open: (phone: string) => Promise<T>, ttlMs = 30 * 60_000, now: () => number = Date.now) {
  const held = new Map<string, { dm: Promise<T>; at: number }>();
  return {
    get(phone: string): { dm: Promise<T>; cached: boolean } {
      const hit = held.get(phone);
      if (hit && now() - hit.at < ttlMs) return { dm: hit.dm, cached: true };
      const dm = open(phone);
      held.set(phone, { dm, at: now() });
      dm.catch(() => { if (held.get(phone)?.dm === dm) held.delete(phone); });
      return { dm, cached: false };
    },
    drop(phone: string): void { held.delete(phone); },
    clear(): void { held.clear(); },
    size(): number { return held.size; },
  };
}

const ARRIVAL_TYPING_KINDS = new Set(["text", "attachment", "group", "voice"]);

export type TypingSpace = { startTyping: () => Promise<unknown>; stopTyping: () => Promise<unknown> };

export function createArrivalTyping(opts: {
  confirmMs?: number;
  enabled?: () => boolean;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (t: unknown) => void;
  onLog?: (msg: string, extra: Record<string, unknown>) => void;
} = {}) {
  const confirmMs = opts.confirmMs ?? 6_000;
  const enabled = opts.enabled ?? (() => true);
  const setTimer = opts.setTimer ?? ((fn, ms) => setTimeout(fn, ms));
  const clearTimer = opts.clearTimer ?? ((t) => clearTimeout(t as ReturnType<typeof setTimeout>));
  const say = opts.onLog ?? ((msg, extra) => log("info", msg, extra));
  const answered = new Set<string>();              // phones Flask has asked typing for
  const waiting = new Map<string, unknown>();      // phone → the timer that takes unconfirmed dots down
  return {
    /** Flask asked for typing on this phone: a reply is coming, and its texts get dots on arrival. */
    confirm(phone: string): void {
      answered.add(phone);
      const t = waiting.get(phone);
      if (t !== undefined) { clearTimer(t); waiting.delete(phone); }
    },
    /** A message arrived. True when the dots were started here. Never throws, never awaited by the caller. */
    onInbound(phone: string | undefined, kind: string | undefined, space: TypingSpace,
              markRead?: () => Promise<unknown>): boolean {
      if (!phone || !kind || !enabled() || !answered.has(phone) || !ARRIVAL_TYPING_KINDS.has(kind)) return false;
      // "Read" goes out with the dots, not seconds after them: a person reads, then types.
      if (markRead) void Promise.resolve().then(markRead).catch(() => undefined);
      const t0 = performance.now();
      void space.startTyping()
        .then(() => say("typing on arrival", { to: last4(phone), ms: Math.round(performance.now() - t0) }))
        .catch((err) => say("typing on arrival failed", { to: last4(phone), error: String(err) }));
      const prev = waiting.get(phone);
      if (prev !== undefined) clearTimer(prev);
      waiting.set(phone, setTimer(() => {
        waiting.delete(phone);
        answered.delete(phone);
        say("typing on arrival unconfirmed", { to: last4(phone), after_ms: confirmMs });
        void space.stopTyping().catch(() => undefined);
      }, confirmMs));
      return true;
    },
    knows(phone: string): boolean { return answered.has(phone); },
  };
}

// ─── HTTP handler (Flask → sidecar) ──────────────────────────────────────────

export type Deps = {
  secret: string;
  /** Is the Spectrum stream currently up? Gates /health and /send. */
  connected: () => boolean;
  /** Open (or reuse) the DM with `phone` and send one text — as a threaded iMessage
   *  reply to `replyTo` (a Photon message id we stored on the inbound row) when given.
   *  Throws on failure, including an unknown `replyTo`. `effect` is one of EFFECTS by name: the
   *  words matter more than the effect, so an effect Photon refuses goes out as a plain text. */
  send: (phone: string, body: string, replyTo?: string, effect?: string) => Promise<{ provider_message_id: string | null; send_ms?: number; effect?: string }>;
  /** Change the words of a text WE sent, in place (Apple: within 15 minutes, 5 times). Throws on failure. */
  editText: (phone: string, messageId: string, body: string) => Promise<void>;
  /** Tapback / emoji reaction on the message `messageId` in the DM with `phone`.
   *  `emoji` is a tapback key (love|like|dislike|laugh|emphasize|question) or a raw
   *  emoji. Throws on failure, including an unknown message id. */
  react: (phone: string, messageId: string, emoji: string) => Promise<{ provider_message_id: string | null }>;
  /** Native "share name and photo" card into the DM with `phone`. Throws on failure. */
  shareContactCard: (phone: string) => Promise<void>;
  /** Read receipt: mark the DM with `phone` read up to `messageId` (one of THEIR
   *  messages; remote iMessage marks the whole chat read — same as a person's
   *  "Read 11:04"). Best-effort by contract. Throws on an unknown id. */
  read: (phone: string, messageId: string) => Promise<void>;
  /** iMessage typing indicator in the DM with `phone`: "start" shows the bubble,
   *  "stop" clears it. Best-effort by contract (the SDK no-ops where unsupported). */
  typing: (phone: string, state: TypingState) => Promise<void>;
  /** Live mini-app card (workout logger, Phase 0): send `url` as an app card into
   *  the DM with `phone`. Returns the Photon message id and a serializable
   *  `card_session` (the fields `edit()` needs later). Throws on failure. */
  sendCard: (phone: string, url: string, live: boolean, layout?: CardLayout) => Promise<{ provider_message_id: string | null; card_session: CardSession | null }>;
  /** Update a previously sent card in place (`edit(app(url), original)`). The
   *  original Message is looked up from this process's memory first, then rebuilt
   *  from `card_session` (survives a sidecar restart as far as the SDK allows). */
  updateCard: (phone: string, cardSession: CardSession, url: string, live?: boolean, layout?: CardLayout) => Promise<void>;
  /** One file into the DM with `phone` as a plain iMessage attachment (the water-break
   *  GIF: `attachment(bytes, {name, mimeType})`). No caption — a GIF bubble stands
   *  alone. Throws on failure. */
  sendAttachment: (phone: string, bytes: Uint8Array, name: string, mimeType: string) => Promise<{ provider_message_id: string | null }>;
  /** Several pictures into the DM with `phone` as ONE message (`group(attachment, attachment, …)`): iMessage shows
   *  two or three side by side and four or more as a stack to swipe through, with one button to save them all.
   *  Each picture is still its own part: `item_ids[i]` is the id a tapback or a reply on picture i comes back
   *  with ("p:i/<message id>"), in the order given. Throws on failure. */
  sendAttachments: (phone: string, files: PictureFile[]) => Promise<{ provider_message_id: string | null; item_ids: (string | null)[] }>;
  /** Inbound kinds step 8: an iMessage poll (iOS 26) into the DM with `phone` —
   *  `poll(title, ...options)`. Returns the poll's Photon message id, which is also the
   *  prefix of every vote's id (step 7) — Flask stores it on the outbound row and routes
   *  the pick back by it. Throws on failure. */
  sendPoll: (phone: string, title: string, options: string[]) => Promise<{ provider_message_id: string | null }>;
  /** Series §3.0 (b): Photon's continuous-share read, IF the SDK exposes one. Left
   *  undefined in this build — spectrum-ts 12.8.0 has no `locations` API — so
   *  GET /location/:phone answers 501 with that reason. */
  getLocation?: (phone: string) => Promise<unknown>;
};

/** The static preview shown in the bubble when the card is NOT live (tapping it
 *  opens `url` in the Spectrum extension's sheet). Mirrors the SDK's AppLayout
 *  text fields; `image` is not exposed here. */
export type CardLayout = {
  caption?: string; subcaption?: string; trailingCaption?: string; trailingSubcaption?: string; summary?: string;
  image?: Uint8Array<ArrayBuffer>; imageTitle?: string; imageSubtitle?: string;
};

// A layout image arrives as base64 JPEG (`imageBase64`) — JSON can't carry bytes. The
// SDK wants `image` and `imageTitle` together, so an image without a title is dropped.
// Stat cards (Flask stat_cards.py image mode) send a picture with NO caption, so the
// bubble is just the picture: the SDK's own OG-derived layout always adds the page
// title twice (over the image + a caption strip).
const MAX_IMAGE_B64 = 2_000_000;
// /send-attachment ceiling: ~4.5 MB of file. The water GIFs are ~0.3–0.6 MB; MMS
// (the SMS-side twin) tops out at 5 MB, so nothing bigger belongs here either.
const MAX_ATTACHMENT_B64 = 6_000_000;
/** /poll bounds. The coach-side tool caps lower (2–4); this is the transport's sanity. */
const MIN_POLL_OPTIONS = 2;
const MAX_POLL_OPTIONS = 6;
const MAX_POLL_TITLE = 200;

export function pickLayout(v: unknown): CardLayout | undefined {
  if (!v || typeof v !== "object") return undefined;
  const o = v as Record<string, unknown>;
  const out: CardLayout = {};
  for (const k of ["caption", "subcaption", "trailingCaption", "trailingSubcaption", "summary", "imageTitle", "imageSubtitle"] as const) {
    if (typeof o[k] === "string" && (o[k] as string).length) out[k] = (o[k] as string).slice(0, 200);
  }
  const b64 = o.imageBase64;
  if (typeof b64 === "string" && b64.length && b64.length <= MAX_IMAGE_B64 && out.imageTitle) {
    const bytes = Uint8Array.from(Buffer.from(b64, "base64"));
    if (bytes.length) out.image = bytes;
  }
  if (!out.image) { delete out.imageTitle; delete out.imageSubtitle; }
  return Object.keys(out).length ? out : undefined;
}

/** What `edit()` needs to update a mini-app card: the sent message's id, the
 *  provider's `miniAppCardSession` handle, and the space it lives in. Serialized
 *  to Flask and stored on the workout session row. */
export type CardSession = {
  id: string;
  miniAppCardSession?: Record<string, string> | null;
  space?: { id: string; type: string; phone?: string } | null;
};

export function serializeCardSession(sent: unknown): CardSession | null {
  const m = sent as { id?: string; miniAppCardSession?: Record<string, string>; space?: { id: string; type: string; phone?: string } } | undefined;
  if (!m?.id) return null;
  return {
    id: m.id,
    miniAppCardSession: m.miniAppCardSession ?? null,
    space: m.space ? { id: m.space.id, type: m.space.type, phone: m.space.phone } : null,
  };
}

/** Rebuild a target `edit()` will accept from a serialized card session: the
 *  provider reads `id` + `miniAppCardSession`; the core builder wants an
 *  outbound Message-shaped object (`id`, `content`, `direction`). */
export function rebuildCardTarget(cs: CardSession): Message {
  return {
    id: cs.id,
    direction: "outbound",
    content: { type: "text", text: "" },
    miniAppCardSession: cs.miniAppCardSession ?? undefined,
    space: cs.space ?? undefined,
  } as unknown as Message;
}

/** The ids of a group send: the message's own id, and one per picture in the order sent ("p:0/<id>", "p:1/<id>", …).
 *  A tapback or a reply on picture i comes back with item_ids[i], so Flask stores one row per picture under it.
 *  null where the SDK gave none. */
export function groupIds(sent: unknown, n: number): { provider_message_id: string | null; item_ids: (string | null)[] } {
  const m = (sent ?? {}) as { id?: unknown; content?: { type?: unknown; items?: unknown } };
  const items = m.content?.type === "group" && Array.isArray(m.content.items) ? (m.content.items as { id?: unknown }[]) : [];
  const idOf = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
  return { provider_message_id: idOf(m.id), item_ids: Array.from({ length: n }, (_, i) => idOf(items[i]?.id)) };
}

export type TypingState = "start" | "stop";
const isTypingState = (v: unknown): v is TypingState => v === "start" || v === "stop";

/** The six iMessage tapbacks by name; anything else is sent as a raw emoji reaction. */
export const TAPBACKS: Record<string, string> = {
  love: Emoji.love, like: Emoji.like, dislike: Emoji.dislike,
  laugh: Emoji.laugh, emphasize: Emoji.emphasize, question: Emoji.question,
};
export function resolveEmoji(v: string): string {
  return TAPBACKS[v.trim().toLowerCase()] ?? v.trim();
}

/** Full-screen and bubble effects by plain name (Flask sends the name; `imessage.effect.message` has the ids). */
export const EFFECTS: Record<string, Parameters<typeof withEffect>[1]> = { ...imessage.effect.message };

/** `attempt` with the effect, then without it when Photon refused it outright. A dispatch that MAY have
 *  landed is never repeated: a second copy is worse than an unknown one. */
export async function sendWithEffect<T>(attempt: (effect?: string) => Promise<T>, effect?: string): Promise<{ sent: T; effect?: string }> {
  if (!effect) return { sent: await attempt() };
  try {
    return { sent: await attempt(effect), effect };
  } catch (err) {
    if (/may have completed|timed? ?out|deadline/i.test(String(err))) throw err;
    log("warn", "effect refused; sending the text plain", { effect, error: String(err) });
    return { sent: await attempt() };
  }
}

/** The target `edit()` needs for one of our own texts, from its stored id alone. */
export const ownTextTarget = (id: string): Message => rebuildCardTarget({ id });

/** What /send-attachment accepts: pictures, and a calendar file (opens in their own calendar app). */
export const ATTACHMENT_MIME = /^(image\/(gif|png|jpeg|webp)|text\/calendar)$/;
/** What may go several-to-a-message: pictures only. */
export const PICTURE_MIME = /^image\/(gif|png|jpeg|webp)$/;
/** Pictures in one message: at least two (one is /send-attachment), and no more than a stack someone would swipe. */
export const MAX_PICTURES = 10;
export type PictureFile = { bytes: Uint8Array; name: string; mimeType: string };

async function readJson(req: Request): Promise<Record<string, unknown> | null> {
  try {
    const v = await req.json();
    return v && typeof v === "object" ? (v as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

const isNonEmptyString = (v: unknown): v is string => typeof v === "string" && v.length > 0;

export function createHandler(deps: Deps): (req: Request) => Promise<Response> {
  return async (req) => {
    if (req.headers.get("X-Internal-Secret") !== deps.secret) {
      return json(401, { ok: false, error: "unauthorized" });
    }
    const { pathname } = new URL(req.url);

    if (req.method === "GET" && pathname === "/health") {
      const up = deps.connected();
      // Line count isn't exposed by automatic discovery; `lines` is the boolean the handoff allows.
      return json(up ? 200 : 503, { ok: up, lines: up, connected: up });
    }

    if (req.method === "POST" && pathname === "/send") {
      const body = await readJson(req);
      if (!body || !isNonEmptyString(body.phone) || !isNonEmptyString(body.text)) {
        return json(400, { ok: false, error: "expected JSON {phone, text, reply_to?, effect?}" });
      }
      if (body.reply_to !== undefined && body.reply_to !== null && !isNonEmptyString(body.reply_to)) {
        return json(400, { ok: false, error: "reply_to must be a message id string" });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        const replyTo = isNonEmptyString(body.reply_to) ? body.reply_to : undefined;
        const t0 = performance.now();
        // An unknown effect name is dropped, never a refused text.
        const wanted = isNonEmptyString(body.effect) && Object.hasOwn(EFFECTS, body.effect) ? body.effect : undefined;
        const { provider_message_id, send_ms, effect } = await deps.send(body.phone, body.text, replyTo, wanted);
        // ms = the whole handler (open the DM, the reply target, the send); send_ms = Photon's send alone.
        const ms = Math.round(performance.now() - t0);
        log("info", "send ok", { to: last4(body.phone), provider_message_id, chars: body.text.length, ms,
                                 ...(send_ms !== undefined ? { send_ms } : {}), ...(replyTo ? { reply_to: replyTo } : {}), ...(effect ? { effect } : {}) });
        return json(200, { ok: true, provider_message_id, ...(effect ? { effect } : {}) });
      } catch (err) {
        log("error", "send failed", { to: last4(body.phone), error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    if (req.method === "POST" && pathname === "/edit") {
      // The coach fixing a slip in a text it just sent, in place. Which text and what it should say is Flask's.
      const body = await readJson(req);
      if (!body || !isNonEmptyString(body.phone) || !isNonEmptyString(body.message_id) || !isNonEmptyString(body.text)) {
        return json(400, { ok: false, error: "expected JSON {phone, message_id, text}" });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        await deps.editText(body.phone, body.message_id, body.text);
        log("info", "edit ok", { to: last4(body.phone), id: body.message_id, chars: body.text.length });
        return json(200, { ok: true });
      } catch (err) {
        log("error", "edit failed", { to: last4(body.phone), id: body.message_id, error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    if (req.method === "POST" && pathname === "/react") {
      // A tapback on one of the user's messages. The coach decides WHEN (prompt rules
      // + tools on the Flask side); this route only knows HOW. Target = the Photon
      // message id Flask stored on the inbound row; resolved via space.getMessage.
      const body = await readJson(req);
      if (!body || !isNonEmptyString(body.phone) || !isNonEmptyString(body.message_id) || !isNonEmptyString(body.emoji)) {
        return json(400, { ok: false, error: "expected JSON {phone, message_id, emoji}" });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        const { provider_message_id } = await deps.react(body.phone, body.message_id, body.emoji);
        log("info", "react ok", { to: last4(body.phone), on: body.message_id, emoji: resolveEmoji(body.emoji), provider_message_id });
        return json(200, { ok: true, provider_message_id });
      } catch (err) {
        log("error", "react failed", { to: last4(body.phone), on: body.message_id, error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    if (req.method === "POST" && pathname === "/read") {
      // Flask fires this the moment reply generation begins (right before typing
      // "start") and when it thumbs-ups a suppressed ack — so the user sees "Read"
      // before the dots, the way a person reads, then types, then sends.
      const body = await readJson(req);
      if (!body || !isNonEmptyString(body.phone) || !isNonEmptyString(body.message_id)) {
        return json(400, { ok: false, error: "expected JSON {phone, message_id}" });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        await deps.read(body.phone, body.message_id);
        log("info", "read", { to: last4(body.phone), upto: body.message_id });
        return json(200, { ok: true });
      } catch (err) {
        log("warn", "read failed", { to: last4(body.phone), upto: body.message_id, error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    if (req.method === "POST" && pathname === "/typing") {
      // Flask fires "start" the moment it begins generating a reply for an iMessage
      // user (after the read-buffer, not during it — a friend reads, then types) and
      // "stop" on any path where no iMessage reply will follow (error, SMS failover).
      // The bubble also clears itself when /send lands. Default state is "start".
      const body = await readJson(req);
      const state = body?.state ?? "start";
      if (!body || !isNonEmptyString(body.phone) || !isTypingState(state)) {
        return json(400, { ok: false, error: 'expected JSON {phone, state?: "start"|"stop"}' });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        const t0 = performance.now();
        await deps.typing(body.phone, state);
        log("info", "typing", { to: last4(body.phone), state, ms: Math.round(performance.now() - t0) });
        return json(200, { ok: true, state });
      } catch (err) {
        log("warn", "typing failed", { to: last4(body.phone), state, error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    // Series §3.0 experiment (b): Photon's continuous-share API. spectrum-ts 12.8.0
    // (installed = latest on npm) exposes no `locations` on the iMessage provider and
    // Photon's docs have no location section — so this answers with the exact reason
    // instead of pretending. Swap the body for the real call the day the SDK has one.
    if (req.method === "GET" && pathname.startsWith("/location/")) {
      const phone = decodeURIComponent(pathname.slice("/location/".length));
      if (!phone) return json(400, { ok: false, error: "expected /location/:phone" });
      if (!deps.getLocation) {
        log("info", "location api unavailable", { to: last4(phone), sdk: "spectrum-ts 12.8.0" });
        return json(501, { ok: false, error: "imessage(app).locations is not available in spectrum-ts 12.8.0 (no locations API in the SDK typings or Photon docs as of 2026-09-14)" });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        return json(200, { ok: true, location: await deps.getLocation(phone) });
      } catch (err) {
        return json(502, { ok: false, error: err instanceof Error ? err.message : String(err) });
      }
    }

    if (req.method === "POST" && pathname === "/send-card") {
      let body: { phone?: unknown; url?: unknown; live?: unknown; layout?: unknown };
      try { body = (await req.json()) as typeof body; } catch { return json(400, { ok: false, error: "invalid json" }); }
      if (typeof body.phone !== "string" || !body.phone || typeof body.url !== "string" || !/^https?:\/\//.test(body.url)) {
        return json(400, { ok: false, error: "expected { phone, url (http/https), live?, layout? }" });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        const layout = pickLayout(body.layout);
        const { provider_message_id, card_session } = await deps.sendCard(body.phone, body.url, body.live !== false, layout);
        log("info", "card sent", { to: last4(body.phone), id: provider_message_id, live: body.live !== false, layout: !!layout, image: !!layout?.image });
        return json(200, { ok: true, provider_message_id, card_session });
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        log("warn", "card send failed", { to: last4(body.phone), error: msg });
        return json(502, { ok: false, error: msg });
      }
    }

    if (req.method === "POST" && pathname === "/update-card") {
      let body: { phone?: unknown; card_session?: unknown; url?: unknown; live?: unknown; layout?: unknown };
      try { body = (await req.json()) as typeof body; } catch { return json(400, { ok: false, error: "invalid json" }); }
      const cs = body.card_session as CardSession | undefined;
      if (typeof body.phone !== "string" || !body.phone || typeof body.url !== "string" || !/^https?:\/\//.test(body.url)
          || !cs || typeof cs !== "object" || typeof cs.id !== "string" || !cs.id) {
        return json(400, { ok: false, error: "expected { phone, card_session: { id, miniAppCardSession? }, url }" });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        await deps.updateCard(body.phone, cs, body.url, body.live === undefined ? undefined : body.live !== false, pickLayout(body.layout));
        log("info", "card updated", { to: last4(body.phone), id: cs.id });
        return json(200, { ok: true });
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        log("warn", "card update failed", { to: last4(body.phone), id: cs.id, error: msg });
        return json(502, { ok: false, error: msg });
      }
    }

    if (req.method === "POST" && pathname === "/send-attachment") {
      // A file as its own bubble (water-break GIF). JSON can't carry bytes, so the
      // body is base64; the sidecar decodes and hands the SDK a Buffer. Pictures and
      // calendar files only (ATTACHMENT_MIME) — it shouldn't quietly become a file pipe.
      const body = await readJson(req);
      if (!body || !isNonEmptyString(body.phone) || !isNonEmptyString(body.name)
          || !isNonEmptyString(body.mime_type) || !isNonEmptyString(body.data_base64)) {
        return json(400, { ok: false, error: "expected JSON {phone, name, mime_type, data_base64}" });
      }
      if (!ATTACHMENT_MIME.test(body.mime_type)) {
        return json(400, { ok: false, error: "mime_type must be image/gif|png|jpeg|webp or text/calendar" });
      }
      if (body.data_base64.length > MAX_ATTACHMENT_B64) {
        return json(400, { ok: false, error: `data_base64 over ${MAX_ATTACHMENT_B64} chars` });
      }
      const bytes = Uint8Array.from(Buffer.from(body.data_base64, "base64"));
      if (!bytes.length) return json(400, { ok: false, error: "data_base64 decoded to nothing" });
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        const { provider_message_id } = await deps.sendAttachment(body.phone, bytes, body.name, body.mime_type);
        log("info", "attachment sent", { to: last4(body.phone), provider_message_id, name: body.name, mime: body.mime_type, bytes: bytes.length });
        return json(200, { ok: true, provider_message_id });
      } catch (err) {
        log("error", "attachment failed", { to: last4(body.phone), name: body.name, error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    if (req.method === "POST" && pathname === "/send-attachments") {
      // Several pictures as one message, which iMessage shows as one stack to swipe through (the five story-card
      // styles). Same rules per picture as /send-attachment; pictures only.
      const body = await readJson(req);
      const items: unknown[] | null = body && Array.isArray(body.items) ? body.items : null;
      if (!body || !isNonEmptyString(body.phone) || !items) {
        return json(400, { ok: false, error: "expected JSON {phone, items: [{name, mime_type, data_base64}, …]}" });
      }
      if (items.length < 2 || items.length > MAX_PICTURES) {
        return json(400, { ok: false, error: `items must hold 2 to ${MAX_PICTURES} pictures` });
      }
      const files: PictureFile[] = [];
      for (const [i, raw] of items.entries()) {
        const it = (raw ?? {}) as Record<string, unknown>;
        if (!isNonEmptyString(it.name) || !isNonEmptyString(it.mime_type) || !isNonEmptyString(it.data_base64)) {
          return json(400, { ok: false, error: `items[${i}]: expected {name, mime_type, data_base64}` });
        }
        if (!PICTURE_MIME.test(it.mime_type)) {
          return json(400, { ok: false, error: `items[${i}]: mime_type must be image/gif|png|jpeg|webp` });
        }
        if (it.data_base64.length > MAX_ATTACHMENT_B64) {
          return json(400, { ok: false, error: `items[${i}]: data_base64 over ${MAX_ATTACHMENT_B64} chars` });
        }
        const bytes = Uint8Array.from(Buffer.from(it.data_base64, "base64"));
        if (!bytes.length) return json(400, { ok: false, error: `items[${i}]: data_base64 decoded to nothing` });
        files.push({ bytes, name: it.name, mimeType: it.mime_type });
      }
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        const { provider_message_id, item_ids } = await deps.sendAttachments(body.phone, files);
        log("info", "attachments sent", { to: last4(body.phone), provider_message_id, pictures: files.length,
          names: files.map((f) => f.name), bytes: files.reduce((n, f) => n + f.bytes.length, 0) });
        return json(200, { ok: true, provider_message_id, item_ids });
      } catch (err) {
        log("error", "attachments failed", { to: last4(body.phone), pictures: files.length, error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    if (req.method === "POST" && pathname === "/poll") {
      // Step 8: an iMessage poll as its own bubble. The coach decides WHAT to ask and
      // WHEN (Flask: send_poll tool + "prescribe, don't poll a beginner"); this route
      // only knows HOW. Options come back trimmed; blanks are a 400, not a silent drop.
      const body = await readJson(req);
      if (!body || !isNonEmptyString(body.phone) || !isNonEmptyString(body.title) || !Array.isArray(body.options)) {
        return json(400, { ok: false, error: "expected JSON {phone, title, options: string[]}" });
      }
      if (body.title.length > MAX_POLL_TITLE) return json(400, { ok: false, error: `title over ${MAX_POLL_TITLE} chars` });
      const options = (body.options as unknown[]).map((o) => (typeof o === "string" ? o.trim() : ""));
      if (options.length < MIN_POLL_OPTIONS || options.length > MAX_POLL_OPTIONS) {
        return json(400, { ok: false, error: `options must have ${MIN_POLL_OPTIONS}–${MAX_POLL_OPTIONS} entries` });
      }
      if (options.some((o) => !o)) return json(400, { ok: false, error: "every option must be a non-empty string" });
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        const { provider_message_id } = await deps.sendPoll(body.phone, body.title, options);
        log("info", "poll sent", { to: last4(body.phone), provider_message_id, options: options.length });
        return json(200, { ok: true, provider_message_id });
      } catch (err) {
        log("error", "poll failed", { to: last4(body.phone), error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    if (req.method === "POST" && pathname === "/contact-card") {
      const body = await readJson(req);
      if (!body || !isNonEmptyString(body.phone)) return json(400, { ok: false, error: "expected JSON {phone}" });
      if (!deps.connected()) return json(503, { ok: false, error: "spectrum stream not connected" });
      try {
        await deps.shareContactCard(body.phone);
        return json(200, { ok: true });
      } catch (err) {
        log("error", "contact-card failed", { to: last4(body.phone), error: String(err) });
        return json(502, { ok: false, error: String(err) });
      }
    }

    return json(404, { ok: false, error: "not found" });
  };
}

// ─── inbound payload builder (Photon → sidecar) ──────────────────────────────

export type InboundPayload = {
  phone: string;
  text: string;
  provider_message_id: string;
  chat_guid: string;
  service: string | null;
  line_phone: string | null;
  timestamp: string;
  attachments: { name: string; mime_type: string; size: number | null }[];
  /** Set when the inbound is a tapback/emoji reaction on one of our messages
   *  (workout logger Phase 5: 👍 on a per-exercise message). text is "" then. */
  reaction?: { emoji: string; target_id: string | null };
  /** Set when the inbound retry queue gave up fetching attachment bytes (Photon
   *  outage outlasted its window) and forwarded text-only: how many were lost.
   *  Flask keeps the "a picture came" marker so the coach can say it didn't get it. */
  attachments_unavailable?: number;
  /** Inbound kinds initiative (2026-11-14): the content kinds beyond text / image /
   *  reaction this inbound carried, present only when one did. Step 5a: `voice` — the
   *  memo rides in attachment_N with an audio/* mime; Flask stores "a voice memo came"
   *  (never "a picture") and, until transcription (5b), replies text-only and says so. */
  kinds?: string[];
  /** Step 7: a vote on a poll WE sent (`poll_option`). `text` already names the pick in
   *  words; this is the structured copy. `poll_id` = the poll's Photon message id (the
   *  prefix of the vote's id before `:<sender>:`), null if the id didn't carry one. */
  poll?: { poll_id: string | null; title: string; option: string; selected: boolean; options: string[] };
  /** Set when they long-pressed one of the texts in the thread and replied to THAT one: its message id
   *  (one of ours, or their own). Flask looks the text up; the words themselves stay in `text`. */
  reply_to?: string;
};
export type InboundFile = { name: string; mimeType: string; bytes: Uint8Array };
export type BuildInboundOpts = {
  /** Don't call `read()` on attachments; count them into `attachments_unavailable`
   *  instead. The retry queue's last resort — the text still reaches Flask. */
  skipAttachments?: boolean;
  /** Content kinds beyond text / attachment / reaction to forward (lowercase names:
   *  "voice", later "contact", "poll_option", …). Defaults to the INBOUND_EXTRA_KINDS
   *  env (comma list). Unset = nothing new is forwarded — a deploy is a no-op until the
   *  flag names a kind, and unsetting it is the rollback. */
  extraKinds?: ReadonlySet<string>;
  /** The most one attachment, and one whole message's attachments, may weigh (bytes).
   *  Default to the INBOUND_ATTACHMENT_MAX_BYTES / INBOUND_MESSAGE_MAX_BYTES envs. */
  maxAttachmentBytes?: number;
  maxMessageBytes?: number;
};

// Upload limits (2026-12-25). Nothing bounded what one inbound could make us hold: every
// attachment was read whole into memory here and again in Flask, whatever its size (a long
// video, a folder of scans). An attachment over the limit is not fetched when the provider
// says its size up front, and dropped right after the read when it does not; either way it
// is forwarded as `attachments_unavailable`, the path an outage already takes, so the words
// still arrive and the coach can say the file did not come through. A phone photo is 2-10 MB
// and Flask opens a PDF up to 10 MB, so nothing the coach can read is near these.
export const INBOUND_ATTACHMENT_MAX_BYTES = 25_000_000;
export const INBOUND_MESSAGE_MAX_BYTES = 60_000_000;

/** A positive whole number of bytes from an env string, or the fallback. */
export function parseByteLimit(raw: string | undefined, fallback: number): number {
  const n = Number((raw ?? "").trim());
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : fallback;
}

/** INBOUND_EXTRA_KINDS="voice, poll_option" → {"voice","poll_option"}; unset → empty. */
export function parseExtraKinds(raw: string | undefined): Set<string> {
  return new Set((raw ?? "").split(",").map((k) => k.trim().toLowerCase()).filter(Boolean));
}

const AUDIO_EXT: Record<string, string> = {
  "audio/x-caf": "caf", "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac",
  "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav", "audio/ogg": "ogg", "audio/amr": "amr",
};

/**
 * Turn one `[space, message]` tick into the Flask payload. Returns null for
 * anything we deliberately don't forward (our own echoes, other platforms,
 * reactions/typing/etc.). Reads attachment bytes exactly once.
 */
export async function buildInbound(
  space: Space,
  message: Message,
  opts: BuildInboundOpts = {},
): Promise<{ payload: InboundPayload; files: InboundFile[] } | null> {
  if (message.direction === "outbound") return null;
  if (message.platform !== "imessage") return null;
  // iMessage sender extras (address/service) arrive via the provider's userSchema;
  // structural read keeps this testable without a live platform narrow.
  const sender = message.sender as (typeof message.sender & { address?: string; service?: string }) | undefined;
  if (!sender?.id) return null;

  // Threaded replies wrap the real content; unwrap one level, keeping WHICH text they replied to
  // (dropped until 2026-12-21: "this one" on the third of five bubbles reached the coach as "this one").
  let content: unknown = message.content;
  let replyTo: string | undefined;
  const unwrap = (node: unknown): unknown => {
    if ((node as { type?: string } | undefined)?.type !== "reply") return node;
    const r = node as { content: unknown; target?: { id?: unknown } };
    if (!replyTo && typeof r.target?.id === "string" && r.target.id) replyTo = r.target.id;
    return r.content;
  };
  content = unwrap(content);
  const c = content as
    | { type: "text"; text: string }
    | { type: "attachment"; id: string; name: string; mimeType: string; size?: number; read: () => Promise<Uint8Array> }
    | { type: "reaction"; emoji: string; target?: { id?: string } }
    | { type: string };

  if (process.env.INBOUND_DEBUG_LOG === "1") {
    // §3.0 experiment (a): what does a Messages location pin look like on the wire?
    // Everything but the phone, verbatim: content kinds (outer + unwrapped), every
    // field name, attachment name/mime/size, the full text.
    const outer = (message.content as { type?: string }).type;
    const fields = c && typeof c === "object" ? Object.keys(c as object) : [];
    const att = (c as { name?: string; mimeType?: string; size?: number });
    log("info", "inbound DEBUG", {
      from: last4(sender.address ?? sender.id), service: sender.service ?? null, id: logId(message.id),
      outer_type: outer, type: (c as { type?: string }).type, fields,
      text: (c as { text?: string }).text ?? null,
      attachment: att.mimeType ? { name: att.name, mime: att.mimeType, size: att.size ?? null } : null,
      contact: (c as { type?: string }).type === "contact" ? JSON.stringify(c, (k, v) => (k === "raw" && typeof v === "string" ? v.slice(0, 2000) : v)).slice(0, 4000) : null,
      richlink: (c as { type?: string }).type === "richlink" ? JSON.stringify(c).slice(0, 1500) : null,
      // A Messages location pin arrived as { type: "custom", raw } (live 2026-09-15) —
      // the provider's escape hatch for content it doesn't model. Dump `raw` (bounded,
      // phone digits redacted) so we can see the actual shape.
      custom: (c as { type?: string }).type === "custom"
        ? JSON.stringify((c as { raw?: unknown }).raw, (_k, v) => (typeof v === "string" ? v.replace(/\+?1?\d{10}\b/g, "…redacted…") : v)).slice(0, 6000)
        : null,
    });
  }

  const files: InboundFile[] = [];
  let unavailable = 0;
  const maxOne = opts.maxAttachmentBytes ?? parseByteLimit(process.env.INBOUND_ATTACHMENT_MAX_BYTES, INBOUND_ATTACHMENT_MAX_BYTES);
  const maxAll = opts.maxMessageBytes ?? parseByteLimit(process.env.INBOUND_MESSAGE_MAX_BYTES, INBOUND_MESSAGE_MAX_BYTES);
  let held = 0;
  // The bytes of one attachment, or null when it is over a limit (see the limits above):
  // not fetched at all when its size is declared, dropped after the read when it is not.
  const readBounded = async (a: { name?: string; mimeType?: string; size?: number; read: () => Promise<Uint8Array> }): Promise<Uint8Array | null> => {
    const over = (n: number) => n > maxOne || held + n > maxAll;
    const declared = typeof a.size === "number" && a.size > 0 ? a.size : null;
    let bytes: Uint8Array | null = null;
    if (declared === null || !over(declared)) {
      bytes = await a.read();
      if (over(bytes.byteLength)) bytes = null;
    }
    if (bytes === null) {
      log("warn", "inbound attachment over the size limit, forwarded as unavailable", {
        id: logId(message.id), mime: a.mimeType ?? null, declared, fetched: declared === null || !over(declared),
        max_attachment: maxOne, max_message: maxAll,
      });
      return null;
    }
    held += bytes.byteLength;
    return bytes;
  };
  const acc: { body: string; reaction?: InboundPayload["reaction"]; poll?: InboundPayload["poll"] } = { body: "" };
  const extra = opts.extraKinds ?? parseExtraKinds(process.env.INBOUND_EXTRA_KINDS);
  const kinds = new Set<string>();

  // Pull ONE content node into the accumulator. Returns true if it was a kind we
  // forward (text / attachment / reaction, plus whatever INBOUND_EXTRA_KINDS opens),
  // false for anything we don't (typing, read, poll, richlink, contact, …).
  const take = async (node: { type?: string } & Record<string, unknown>): Promise<boolean> => {
    if (node.type === "text") {
      const t = (node as { text?: string }).text ?? "";
      acc.body = acc.body ? `${acc.body}\n${t}` : t;
      return true;
    }
    if (node.type === "attachment") {
      const a = node as unknown as { name: string; mimeType: string; size?: number; read: () => Promise<Uint8Array> };
      if (opts.skipAttachments) {
        unavailable += 1;
        return true;
      }
      // `read()` fetches the bytes from Photon — the call that fails during an
      // upstream outage (live 2026-09-28: "Service temporarily unavailable").
      const bytes = await readBounded(a);
      if (bytes === null) {
        unavailable += 1;
        return true;
      }
      files.push({ name: a.name, mimeType: a.mimeType, bytes });
      return true;
    }
    if (node.type === "reaction") {
      const r = node as unknown as { emoji: string; target?: { id?: string } };
      acc.reaction = { emoji: r.emoji, target_id: r.target?.id ?? null };
      return true;
    }
    if (node.type === "voice" && extra.has("voice")) {
      // Step 5a. The provider hands an iMessage audio message over as `voice`
      // ({ id, name, mimeType: audio/*, size, read }) — until now a kind we dropped, so
      // every voice memo vanished without a trace. Forwarded exactly like a photo
      // (bytes in attachment_N, the audio mime on the part) plus kinds:["voice"], so
      // Flask can store the honest marker and, once transcription lands (5b), listen.
      const v = node as unknown as { id?: string; name?: string; mimeType: string; size?: number; read: () => Promise<Uint8Array> };
      kinds.add("voice");
      if (opts.skipAttachments) {
        unavailable += 1;
        return true;
      }
      const name = v.name || `voice-memo.${AUDIO_EXT[v.mimeType.toLowerCase()] ?? "audio"}`;
      const bytes = await readBounded(v);
      if (bytes === null) {
        unavailable += 1;
        return true;
      }
      files.push({ name, mimeType: v.mimeType, bytes });
      return true;
    }
    if (node.type === "poll_option" && extra.has("poll_option")) {
      // Step 7. A vote on a poll we sent: { option: {title, optionIdentifier?}, poll: {title?,
      // options, pollMessageGuid?}, selected, title (= the OPTION's title, not the poll's),
      // pollMessageGuid? }. iMessage polls have NO title (the API field never renders; 12.8 refused to
      // cache one — every vote dropped inside the SDK; 12.11+ keys on the guid instead), so the
      // poll's title here is usually "" and Flask fills it from its own row by poll_id. The
      // provider's message id is `${pollGuid}:${sender}:${optionId}:${action}:${ms}`.
      // Forwarded as a text inbound that names the pick (the coach reads it like a reply)
      // plus the structured copy for code routing (poll_id → whichever ask sent the poll).
      const po = node as unknown as {
        option?: { title?: string }; poll?: { title?: string; options?: { title?: string }[]; pollMessageGuid?: string };
        selected?: boolean; title?: string; pollMessageGuid?: string;
      };
      const option = po.option?.title ?? po.title ?? "";
      const title = po.poll?.title ?? "";
      const selected = po.selected !== false;
      const marker = `:${sender.id}:`;
      const at = message.id.indexOf(marker);
      const pollId = po.pollMessageGuid || po.poll?.pollMessageGuid || (at > 0 ? message.id.slice(0, at) : null);
      acc.poll = {
        poll_id: pollId, title, option, selected,
        options: (po.poll?.options ?? []).map((o) => o?.title ?? "").filter(Boolean),
      };
      const t = `[${selected ? "picked" : "un-picked"} ${JSON.stringify(option)} on the poll ${JSON.stringify(title)}]`;
      acc.body = acc.body ? `${acc.body}\n${t}` : t;
      kinds.add("poll_option");
      return true;
    }
    return false;
  };

  let took = false;
  if (c.type === "group") {
    // A "group" content bundles multiple sub-messages: { type: "group", items: Message[] }.
    // iMessage delivers a multi-attachment send — or a photo + caption sent together — as ONE
    // group message. Flatten it: concatenate the text parts, collect every attachment, so the
    // whole multipart message isn't dropped. (Live: founder 2026-09-23 sent a receipt photo
    // with a caption, then two photos at once; all vanished because "group" hit the skip path.)
    const items = ((content as { items?: unknown }).items as Array<{ content?: unknown }> | undefined) ?? [];
    for (const it of items) {
      const ic: unknown = unwrap(it?.content);
      if (ic && typeof (ic as { type?: string }).type === "string") {
        took = (await take(ic as { type?: string } & Record<string, unknown>)) || took;
      }
    }
  } else {
    took = await take(c as { type?: string } & Record<string, unknown>);
  }

  if (!took) {
    // Inbound kinds initiative (2026-11-14), step 0: the skip log names the SHAPE of
    // what we drop — outer type (reply wrapper or not), inner type, the content's
    // field names, and for a group each item's type. Names only, never values and
    // never the phone: prod logs teach us the real wire shape of effect / richlink /
    // edit / unsend / voice / poll_option before each one is forwarded.
    const outerType = (message.content as { type?: string }).type;
    const fields = c && typeof c === "object" ? Object.keys(c as object).sort() : [];
    const itemTypes = c.type === "group"
      ? (((content as { items?: unknown }).items as Array<{ content?: { type?: string } }> | undefined) ?? [])
          .map((it) => it?.content?.type ?? "?")
      : undefined;
    log("info", "inbound skipped", {
      from: last4(sender.address ?? sender.id), type: c.type, outer_type: outerType, fields,
      ...(itemTypes ? { item_types: itemTypes } : {}),
    });
    return null; // typing, read, poll, richlink, contact, empty group, … — not coaching input (yet)
  }
  const body = acc.body;
  const reaction = acc.reaction;

  return {
    payload: {
      phone: sender.address ?? sender.id,
      text: body,
      provider_message_id: message.id,
      chat_guid: space.id,
      service: sender.service ?? null,
      line_phone: (space as { phone?: string }).phone ?? null,
      timestamp: message.timestamp.toISOString(),
      attachments: files.map((f) => ({ name: f.name, mime_type: f.mimeType, size: f.bytes.byteLength || null })),
      ...(reaction ? { reaction } : {}),
      ...(unavailable ? { attachments_unavailable: unavailable } : {}),
      ...(kinds.size ? { kinds: [...kinds].sort() } : {}),
      ...(acc.poll ? { poll: acc.poll } : {}),
      ...(replyTo ? { reply_to: replyTo } : {}),
    },
    files,
  };
}

// ─── Inbound retry queue (Photon outage) ─────────────────────────────────────
// Live 2026-09-28 04:44 UTC: Photon's upstream was down for ~14 min. The stream
// kept delivering ticks, but `attachment.read()` (and any Photon call inside the
// build) threw, the loop logged "inbound forward failed" and moved on — two of
// the user's messages were silently lost. Now a failed tick is parked here and
// re-tried on a backoff (default ≈ 8.5 min total). On the last attempt the text
// is forwarded WITHOUT attachment bytes (`attachments_unavailable`) so at least
// the words land and Flask can be honest about the picture. Only then is it
// dropped — loudly.

export type InboundRetryEntry = {
  space: Space;
  message: Message;
  attempts: number;
  dueAt: number;
  firstError: string;
};
export type InboundRetryQueue = {
  push: (space: Space, message: Message, err: unknown) => void;
  /** Process every due entry once. Safe to call on a timer; never throws. */
  tick: () => Promise<void>;
  size: () => number;
};

export function createInboundRetryQueue(opts: {
  /** Build + forward one tick. Throws on failure (same contract as the live path). */
  process: (space: Space, message: Message, build: BuildInboundOpts) => Promise<void>;
  backoffMs?: number[];
  now?: () => number;
}): InboundRetryQueue {
  const backoff = opts.backoffMs ?? [5_000, 15_000, 30_000, 60_000, 120_000, 300_000];
  const now = opts.now ?? Date.now;
  const entries: InboundRetryEntry[] = [];
  let ticking = false;

  return {
    push: (space, message, err) => {
      if (entries.some((e) => e.message.id === message.id)) return;
      entries.push({ space, message, attempts: 0, dueAt: now() + backoff[0]!, firstError: String(err) });
      log("warn", "inbound parked for retry", { id: logId(message.id), error: String(err), retry_in_ms: backoff[0] });
    },
    tick: async () => {
      if (ticking) return; // a slow retry must not overlap the next timer fire
      ticking = true;
      try {
        for (const e of [...entries]) {
          if (e.dueAt > now()) continue;
          const last = e.attempts >= backoff.length - 1;
          try {
            // Last attempt: text-only, so the words land even if Photon still
            // won't serve the bytes.
            await opts.process(e.space, e.message, { skipAttachments: last });
            entries.splice(entries.indexOf(e), 1);
            log("info", "inbound retry ok", { id: logId(e.message.id), attempts: e.attempts + 1, text_only: last });
          } catch (err) {
            e.attempts += 1;
            if (e.attempts >= backoff.length) {
              entries.splice(entries.indexOf(e), 1);
              log("error", "inbound dropped after retries", {
                id: logId(e.message.id), attempts: e.attempts, first_error: e.firstError, last_error: String(err),
              });
              continue;
            }
            e.dueAt = now() + backoff[e.attempts]!;
            log("warn", "inbound retry failed", { id: logId(e.message.id), attempts: e.attempts, error: String(err), retry_in_ms: backoff[e.attempts] });
          }
        }
      } finally {
        ticking = false;
      }
    },
    size: () => entries.length,
  };
}

// ─── Flask forwarder ─────────────────────────────────────────────────────────

export type ForwardConfig = {
  flaskUrl: string;
  secret: string;
  fetchImpl?: typeof fetch;
  /** Waits between attempts; length+1 = max attempts. Default 3 attempts. */
  backoffMs?: number[];
  timeoutMs?: number;
};

/**
 * POST the payload to Flask's /internal/inbound. JSON when there are no files,
 * multipart (`payload` JSON field + `attachment_N` parts) when there are.
 * Retries 5xx/network errors (default 3 attempts); 4xx is returned as-is —
 * Flask rejected it on purpose and a retry would say the same thing.
 */
export async function forwardInbound(
  payload: InboundPayload,
  files: InboundFile[],
  cfg: ForwardConfig,
): Promise<Response> {
  const doFetch = cfg.fetchImpl ?? fetch;
  const backoff = cfg.backoffMs ?? [1000, 3000];
  const url = cfg.flaskUrl.replace(/\/+$/, "") + "/internal/inbound";

  const build = (): RequestInit => {
    const headers: Record<string, string> = { "X-Internal-Secret": cfg.secret };
    if (files.length === 0) {
      headers["Content-Type"] = "application/json";
      return { method: "POST", headers, body: JSON.stringify(payload) };
    }
    const form = new FormData();
    form.set("payload", JSON.stringify(payload));
    files.forEach((f, i) =>
      form.set(`attachment_${i}`, new Blob([new Uint8Array(f.bytes)], { type: f.mimeType }), f.name));
    return { method: "POST", headers, body: form };
  };

  let lastErr: unknown = null;
  for (let attempt = 0; attempt <= backoff.length; attempt++) {
    try {
      const res = await doFetch(url, { ...build(), signal: AbortSignal.timeout(cfg.timeoutMs ?? 20_000) });
      if (res.status < 500) return res; // 2xx, or a deliberate 4xx — don't retry
      lastErr = new Error(`flask ${res.status}`);
    } catch (err) {
      lastErr = err;
    }
    if (attempt < backoff.length) await sleep(backoff[attempt]!);
  }
  throw lastErr instanceof Error ? lastErr : new Error(String(lastErr));
}

// ─── bootstrap ───────────────────────────────────────────────────────────────

function requireEnv(...names: string[]): string {
  for (const n of names) {
    const v = process.env[n];
    if (v) return v;
  }
  log("error", `missing required env: ${names.join(" or ")}`);
  process.exit(1);
}

async function main() {
  const projectId = requireEnv("SPECTRUM_PROJECT_ID", "PROJECT_ID");
  const projectSecret = requireEnv("SPECTRUM_PROJECT_SECRET", "PROJECT_SECRET");
  const secret = requireEnv("INTERNAL_SHARED_SECRET");
  const flaskUrl = requireEnv("FLASK_INTERNAL_URL");
  const port = Number(process.env.PORT ?? 8080);

  type App = Awaited<ReturnType<typeof connect>>;
  let current: App | null = null;

  const connect = () =>
    Spectrum({ projectId, projectSecret, providers: [imessage.config()] });

  /** Sent mini-app card Messages by id — `edit()` needs the original object. */
  const sentCards = new Map<string, Message>();

  const dmFor = async (app: App, phone: string) => {
    const im = imessage(app);
    const user = await im.user(phone);
    return im.space.create(user); // 1:1 DM; shared-pool routes the line automatically
  };
  // The DM per phone, opened once (typing and read receipts only: a stale handle there costs
  // a bubble, never a message). Cleared whenever the stream reconnects.
  const dms = createDmCache((phone: string) => {
    const app = current;
    if (!app) return Promise.reject(new Error("spectrum stream not connected"));
    return dmFor(app, phone);
  });
  /** `fn` on the cached DM; if that throws on a reused handle, once more on a fresh one. */
  const onDm = async <R>(phone: string, fn: (dm: Awaited<ReturnType<typeof dmFor>>) => Promise<R>): Promise<R> => {
    const got = dms.get(phone);
    try {
      return await fn(await got.dm);
    } catch (err) {
      dms.drop(phone);
      if (!got.cached) throw err;
      return await fn(await dms.get(phone).dm);
    }
  };
  const arrivalTyping = createArrivalTyping({ enabled: () => process.env.TYPING_ON_ARRIVAL !== "0" });

  const deps: Deps = {
    secret,
    connected: () => current !== null,
    send: async (phone, body, replyTo, effectName) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      const target = replyTo ? await dm.getMessage(replyTo) : undefined;
      if (replyTo && !target) throw new Error(`reply_to message not found: ${replyTo}`);
      const t0 = performance.now();
      const { sent, effect } = await sendWithEffect((name) => {
        const id = name ? EFFECTS[name] : undefined;
        const content = id ? withEffect(body, id) : text(body);
        return dm.send(target ? reply(content, target) : content);
      }, effectName);
      const send_ms = Math.round(performance.now() - t0);
      // iMessage clears the typing bubble when a message lands; this is the belt
      // to that suspenders — never let a stale "typing…" outlive the reply.
      clearTypingInBackground(dm);
      return { provider_message_id: (Array.isArray(sent) ? sent[0]?.id : sent?.id) ?? null, send_ms, effect };
    },
    editText: async (phone, messageId, body) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      await dm.send(edit(text(body), ownTextTarget(messageId)));
    },
    react: async (phone, messageId, emoji) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      const target = await dm.getMessage(messageId);
      if (!target) throw new Error(`message not found: ${messageId}`);
      const sent = await dm.send(reaction(resolveEmoji(emoji), target));
      return { provider_message_id: sent?.id ?? null };
    },
    read: async (phone, messageId) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      const target = await dm.getMessage(messageId);
      if (!target) throw new Error(`message not found: ${messageId}`);
      await dm.read(target);
    },
    typing: async (phone, state) => {
      if (!current) throw new Error("spectrum stream not connected");
      if (state === "start") arrivalTyping.confirm(phone);   // Flask answers this phone: dots on arrival from now on
      await onDm(phone, (dm) => (state === "start" ? dm.startTyping() : dm.stopTyping()));
    },
    shareContactCard: async (phone) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      await imessage(dm).shareContactCard();
    },
    sendCard: async (phone, url, live, layout) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      // spectrum-ts 12.16: AppOptions.layout is the decoded layout OBJECT; core asApp wraps it
      // in its own accessor and skips the Open-Graph fetch. (12.8 wanted an accessor function
      // here — passing one to 12.16 fails the schema: "expected object, received function",
      // every image/static card refused, live 2026-11-14 after #323.)
      const sent = await dm.send(appCard(url, layout ? { live, layout } : { live }));
      const msg = Array.isArray(sent) ? sent[0] : sent;
      const cs = serializeCardSession(msg);
      // Keep the SDK's own Message for in-place edits: `edit()` wants the object
      // `send` returned (a refetched id comes back wrapped as inbound).
      if (msg && cs) sentCards.set(cs.id, msg as Message);
      return { provider_message_id: cs?.id ?? null, card_session: cs };
    },
    updateCard: async (phone, cardSession, url, live, layout) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      const target = sentCards.get(cardSession.id) ?? rebuildCardTarget(cardSession);
      const opts: Parameters<typeof appCard>[1] = {};
      if (live !== undefined) opts.live = live;
      if (layout) opts.layout = layout;
      await dm.send(edit(appCard(url, opts), target));
      // The provider refreshes miniAppCardSession on the target after each update.
      sentCards.set(cardSession.id, target);
    },
    sendAttachment: async (phone, bytes, name, mimeType) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      const sent = await dm.send(attachment(Buffer.from(bytes), { name, mimeType }));
      clearTypingInBackground(dm);
      return { provider_message_id: (Array.isArray(sent) ? sent[0]?.id : sent?.id) ?? null };
    },
    sendAttachments: async (phone, files) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      const parts = files.map((f) => attachment(Buffer.from(f.bytes), { name: f.name, mimeType: f.mimeType }));
      const [first, second, ...rest] = parts;
      if (!first || !second) throw new Error("a group needs at least two pictures");
      const sent = await dm.send(group(first, second, ...rest));
      clearTypingInBackground(dm);
      return groupIds(Array.isArray(sent) ? sent[0] : sent, files.length);
    },
    sendPoll: async (phone, title, options) => {
      const app = current;
      if (!app) throw new Error("spectrum stream not connected");
      const dm = await dmFor(app, phone);
      // The provider's `case "poll"` → remote.polls.create(chat, title, options); the
      // returned record's id is the poll message guid every later vote id starts with.
      const sent = await dm.send(poll(title, options));
      clearTypingInBackground(dm);
      return { provider_message_id: (Array.isArray(sent) ? sent[0]?.id : sent?.id) ?? null };
    },
  };

  // Railway private networking is IPv6-only; '::' binds dual-stack.
  Bun.serve({ hostname: "::", port, fetch: createHandler(deps) });
  log("info", "http listening", { port, hostname: "::", flask: flaskUrl });

  // spectrum-ts 12.10+ no longer registers SIGINT/SIGTERM handlers or calls process.exit for
  // us (release notes). Railway sends SIGTERM on every redeploy: close the stream cleanly so
  // the cursor is flushed and the next container's catch-up starts where this one stopped.
  for (const sig of ["SIGTERM", "SIGINT"] as const) {
    process.once(sig, async () => {
      log("info", "shutdown", { signal: sig, retry_queue: retryQueue.size() });
      try { await current?.stop(); } catch (err) { log("warn", "stop failed", { error: String(err) }); }
      process.exit(0);
    });
  }

  // One inbound tick → Flask. Shared by the live loop and the retry queue.
  const processInbound = async (space: Space, message: Message, build: BuildInboundOpts = {}) => {
    const built = await buildInbound(space, message, build);
    if (!built) return;
    const { payload, files } = built;
    log("info", "inbound", {
      from: last4(payload.phone), id: payload.provider_message_id,
      chars: payload.text.length, attachments: files.length, service: payload.service,
      ...(payload.attachments_unavailable ? { attachments_unavailable: payload.attachments_unavailable } : {}),
    });
    const res = await forwardInbound(payload, files, { flaskUrl, secret });
    if (!res.ok) log("warn", "flask rejected inbound", { status: res.status, id: payload.provider_message_id });
  };
  const retryQueue = createInboundRetryQueue({ process: processInbound });
  setInterval(() => { retryQueue.tick().catch((err) => log("error", "inbound retry tick failed", { error: String(err) })); }, 5_000);

  // Stream loop with reconnect-and-backoff. One thrown error must never end
  // the process; a per-message failure (Flask down, Photon upstream down) is
  // parked in the retry queue and the stream keeps draining so the next
  // inbound isn't lost behind it.
  let backoffMs = 1000;
  for (;;) {
    let app: App | null = null;
    try {
      app = await connect();
      current = app;
      dms.clear();
      backoffMs = 1000;
      log("info", "spectrum connected", { providers: ["imessage"] });

      for await (const [space, message] of app.messages) {
        // Every inbound tick, by TYPE (never body): live 2026-09-11 the founder sent a
        // calendar screenshot and this process logged nothing — a silent stream is
        // undiagnosable. This line tells us whether Photon delivered it at all, and as what.
        if (message.direction !== "outbound") {
          const ct = (message.content as { type?: string } | undefined)?.type ?? "none";
          const inner = ct === "reply" ? ((message.content as { content?: { type?: string } }).content?.type ?? "none") : undefined;
          log("info", "stream tick", { id: logId(message.id), platform: message.platform, content_type: ct, ...(inner ? { inner_type: inner } : {}) });
          // Dots the moment their text lands, for someone Flask answers (see createArrivalTyping).
          const from = message.sender as { id?: string; address?: string } | undefined;
          arrivalTyping.onInbound(from?.address ?? from?.id, inner ?? ct, space as unknown as TypingSpace,
                                  () => (space as unknown as { read: (m: Message) => Promise<unknown> }).read(message));
        }
        try {
          await processInbound(space, message);
        } catch (err) {
          log("error", "inbound forward failed", { error: String(err), id: logId(message.id) });
          retryQueue.push(space, message, err);
        }
      }
      log("warn", "spectrum stream ended; reconnecting");
    } catch (err) {
      log("error", "spectrum stream error", { error: String(err), retry_in_ms: backoffMs });
    } finally {
      current = null;
      if (app) await app.stop().catch(() => {});
    }
    await sleep(backoffMs);
    backoffMs = Math.min(backoffMs * 2, 60_000);
  }
}

if (import.meta.main) {
  main().catch((err) => {
    log("error", "fatal", { error: String(err) });
    process.exit(1);
  });
}
