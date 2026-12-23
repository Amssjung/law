import { afterEach, describe, expect, it, vi } from "vitest";
import { watchDesk } from "./liveDesk";

class Socket {
  static OPEN = 1;
  static instances: Socket[] = [];
  readyState = 1;
  send = vi.fn();
  close = vi.fn();
  onopen!: () => void;
  onmessage!: (event: { data: string }) => void;
  onclose!: (event: { code: number }) => void;
  url: string;
  constructor(url: string) {
    this.url = url;
    Socket.instances.push(this);
  }
  receive(type: string) { this.onmessage({ data: JSON.stringify({ type }) }); }
}

function setup() {
  vi.useFakeTimers();
  vi.stubGlobal("WebSocket", Socket);
  Socket.instances = [];
  const handlers = { changed: vi.fn(), offline: vi.fn(), ready: vi.fn(), denied: vi.fn() };
  const stop = watchDesk("https://firm.example", "synthetic", handlers);
  const ws = Socket.instances[0];
  ws.onopen();
  return { ws, handlers, stop };
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("desk signals", () => {
  it("authenticates in the first frame and never forwards payloads", () => {
    const { ws, handlers, stop } = setup();
    expect(ws.url).toBe("wss://firm.example/ws/v1/desk/");
    expect(JSON.parse(ws.send.mock.calls[0][0]).token).toBe("synthetic");
    ws.receive("desk_changed");
    expect(handlers.changed).not.toHaveBeenCalled();
    ws.receive("ready");
    ws.onmessage({ data: '{"type":"desk_changed","detail":"private"}' });
    expect(handlers.changed.mock.calls).toEqual([[]]);
    vi.advanceTimersByTime(30000);
    expect(ws.send).toHaveBeenLastCalledWith('{"type":"check"}');
    ws.receive("alive");
    stop();
    ws.receive("desk_changed");
    expect(handlers.changed).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("reconnects after interruption but stops on revocation", () => {
    const { ws, handlers } = setup();
    ws.receive("ready");
    ws.onclose({ code: 1006 });
    vi.advanceTimersByTime(1000);
    const next = Socket.instances[1];
    next.receive("ready");
    expect(handlers.ready).toHaveBeenLastCalledWith(true);
    next.receive("access_changed");
    next.onclose({ code: 4401 });
    expect(handlers.denied).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("does not retry a disabled device", () => {
    const { ws, handlers } = setup();
    ws.onclose({ code: 4401 });
    expect(handlers.denied).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
});
