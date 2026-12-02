/* IBKR Options Analyzer dashboard — Shared EventSource SSE connection lifecycle wrapper. */

export function openSseConnection(url, handlers) {
  if (typeof window.EventSource !== "function") {
    throw new Error("Server-Sent Events (EventSource) is unavailable in this browser.");
  }
  var h = handlers || {};
  var es = new window.EventSource(url);
  var closed = false;

  function safeClose() {
    if (closed) return;
    closed = true;
    try {
      es.close();
    } catch (_err) {
      /* ignore */
    }
  }

  Object.keys(h).forEach(function (eventName) {
    if (eventName === "onError" || typeof h[eventName] !== "function") return;
    es.addEventListener(eventName, function (ev) {
      if (closed) return;
      h[eventName](ev);
    });
  });

  if (typeof h.onError === "function") {
    es.onerror = function (errEv) {
      if (closed) return;
      h.onError(errEv);
    };
  }

  return {
    source: es,
    close: safeClose,
    isClosed: function () {
      return closed;
    },
  };
}
