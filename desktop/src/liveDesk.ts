import { CLIENT_VERSION } from "./version";

type Handlers = {
  changed: () => void;
  offline: () => void;
  ready: (reconnected: boolean) => void;
  denied: () => void;
};

export function watchDesk(base: string, token: string, handlers: Handlers) {
  let stopped = false;
  let failures = 0;
  let connected = false;
  let socket: WebSocket;
  let retry: ReturnType<typeof setTimeout>;
  let heartbeat: ReturnType<typeof setInterval>;
  let timeout: ReturnType<typeof setTimeout>;

  function stop() {
    stopped = true;
    clearInterval(heartbeat);
    clearTimeout(timeout);
    clearTimeout(retry);
    socket?.close();
  }

  function connect() {
    const ws = new WebSocket(base.replace(/^http/, "ws") + "/ws/v1/desk/");
    socket = ws;
    let ready = false;
    timeout = setTimeout(() => ws.close(), 15000);
    ws.onopen = () => {
      if (!stopped) ws.send(JSON.stringify({ type: "auth", token, client_version: CLIENT_VERSION }));
    };
    ws.onmessage = (event) => {
      if (stopped || socket !== ws) return;
      let message;
      try {
        message = JSON.parse(event.data);
      } catch {
        ws.close();
        return;
      }
      if (message?.type === "access_changed") {
        stop();
        handlers.denied();
      } else if (!ready && message?.type === "ready") {
        ready = true;
        clearTimeout(timeout);
        heartbeat = setInterval(() => {
          if (ws.readyState !== WebSocket.OPEN) return;
          ws.send(JSON.stringify({ type: "check" }));
          timeout = setTimeout(() => ws.close(), 12000);
        }, 30000);
        handlers.ready(connected || failures > 0);
        connected = true;
        failures = 0;
      } else if (ready && message?.type === "alive") {
        clearTimeout(timeout);
      } else if (ready && message?.type === "desk_changed") {
        handlers.changed();
      }
    };
    ws.onclose = (event) => {
      clearInterval(heartbeat);
      clearTimeout(timeout);
      if (stopped) return;
      if (event.code === 4401) {
        stop();
        handlers.denied();
        return;
      }
      handlers.offline();
      retry = setTimeout(connect, Math.min(30000, 1000 * 2 ** failures++));
    };
  }

  connect();
  return stop;
}
