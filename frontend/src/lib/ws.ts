/** Live WebSocket client: one connection, topic subscriptions, automatic reconnect. */
type Handler = (data: any) => void;

class Live {
  private ws: WebSocket | null = null;
  private handlers = new Map<string, Set<Handler>>();
  private topics = new Set<string>();
  private retry = 0;
  private timer: number | null = null;
  status: "connecting" | "open" | "closed" = "closed";
  lastMessageAt = 0;
  private statusListeners = new Set<(s: string) => void>();

  connect() {
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    this.setStatus("connecting");
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    this.ws = ws;
    ws.onopen = () => {
      this.retry = 0;
      this.setStatus("open");
      if (this.topics.size) ws.send(JSON.stringify({ subscribe: [...this.topics] }));
    };
    ws.onmessage = (ev) => {
      this.lastMessageAt = Date.now();
      try {
        const msg = JSON.parse(ev.data);
        this.handlers.get(msg.type)?.forEach((h) => h(msg.data));
        this.handlers.get("*")?.forEach((h) => h(msg));
      } catch {
        /* ignore malformed frames */
      }
    };
    ws.onclose = (ev) => {
      this.setStatus("closed");
      this.ws = null;
      if (ev.code === 4401 || ev.code === 4403) return; // not signed in: don't hammer the server
      const delay = Math.min(30000, 1000 * 2 ** this.retry++) + Math.random() * 500;
      this.timer = window.setTimeout(() => this.connect(), delay);
    };
  }

  disconnect() {
    if (this.timer) window.clearTimeout(this.timer);
    this.ws?.close();
    this.ws = null;
  }

  subscribe(topics: string[]) {
    topics.forEach((t) => this.topics.add(t));
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ subscribe: topics }));
  }

  unsubscribe(topics: string[]) {
    topics.forEach((t) => this.topics.delete(t));
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ unsubscribe: topics }));
  }

  on(type: string, h: Handler): () => void {
    if (!this.handlers.has(type)) this.handlers.set(type, new Set());
    this.handlers.get(type)!.add(h);
    return () => this.handlers.get(type)?.delete(h);
  }

  onStatus(h: (s: string) => void): () => void {
    this.statusListeners.add(h);
    return () => this.statusListeners.delete(h);
  }

  private setStatus(s: "connecting" | "open" | "closed") {
    this.status = s;
    this.statusListeners.forEach((h) => h(s));
  }
}

export const live = new Live();
