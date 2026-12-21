/* Reusable chat-request failure classifier for Valleymind.
 *
 * Android WebViews do not reliably provide AbortSignal.timeout(), so every
 * timeout below uses an AbortController plus an explicit setTimeout guard.
 * No error bubble is ever appended to conversation history here; this module
 * only classifies failures and renders a transient, retryable UI state.
 */
(function (root) {
  "use strict";

  var MESSAGES = {
    offlineNow: "No internet connection. Check your Wi-Fi or mobile data and try again.",
    noInternet: "Check your internet connection and tap Retry.",
    serverError: "The server ran into an issue. Please try again.",
    rateLimited: "Too many requests right now. Please wait a moment and retry.",
    serverDown: "We couldn't reach Valleymind right now. Please try again in a moment.",
    timeout: "Request timed out. Your connection may be slow \u2014 tap Retry.",
    interrupted: "Connection was interrupted while sending. Tap Retry."
  };

  var EXTERNAL_PROBE = "https://www.gstatic.com/generate_204";
  var retryContexts = {};
  var retrySeq = 0;

  function now() {
    return root.Date ? root.Date.now() : new Date().getTime();
  }

  function cacheBust(url) {
    var base = String(url || "/api/health");
    return base + (base.indexOf("?") === -1 ? "?" : "&") +
      "_vm_cb=" + now() + "&_vm_n=" + Math.random().toString(36).slice(2);
  }

  /* Only short, already user-facing backend copy is reused. Raw browser or
     networking text ("Failed to fetch", stack fragments, URLs) is discarded. */
  function safeServerMessage(value) {
    var text = String(value == null ? "" : value).trim();
    if (!text || text.length > 280) return "";
    if (/\r|\n|\t/.test(text)) return "";
    if (/failed to fetch|fetch failed|load failed|network ?error|typeerror|abort(error|ed)?|undefined|null|https?:\/\//i.test(text)) return "";
    if (/\bat \w+ \(|stack|exception:/i.test(text)) return "";
    return text;
  }

  function isAbortError(err) {
    return !!err && (err.name === "AbortError" || /__vm_stream_timeout__/i.test(String(err.message || "")));
  }

  function isNetworkFailure(err) {
    if (!err) return false;
    if (err.name === "TypeError" || err.name === "AbortError") return true;
    var message = String(err.message || err || "");
    return /failed to fetch|fetch failed|load failed|network ?error|aborted|connection (was )?(reset|lost)|__vm_stream_timeout__/i.test(message);
  }

  function probe(url, options) {
    options = options || {};
    return new Promise(function (resolve) {
      var settled = false;
      var timer = null;
      var controller = null;
      var fetchFn = root.fetch || (typeof fetch === "function" ? fetch : null);

      function finish(ok) {
        if (settled) return;
        settled = true;
        if (timer !== null) {
          try { root.clearTimeout(timer); } catch (e) { }
        }
        resolve(!!ok);
      }

      try {
        var Controller = root.AbortController || (typeof AbortController === "function" ? AbortController : null);
        if (!Controller || typeof fetchFn !== "function") {
          finish(false);
          return;
        }
        controller = new Controller();
        timer = root.setTimeout(function () {
          try { controller.abort(); } catch (e) { }
          finish(false);
        }, options.timeoutMs || 3000);

        fetchFn.call(root, url, {
          method: "GET",
          mode: options.mode || "cors",
          cache: "no-store",
          credentials: options.credentials || "omit",
          signal: controller.signal
        }).then(function (res) {
          // A no-cors probe resolves to an opaque response whose .ok is false
          // even when the request succeeded; reaching fetch's resolve path is
          // the signal we want for the internet probe.
          finish(options.opaqueSuccess ? true : !!(res && res.ok));
        }, function () {
          finish(false);
        });
      } catch (e) {
        finish(false);
      }
    });
  }

  async function classifyChatRequestFailure(input) {
    input = input || {};

    // navigator.onLine is authoritative when it says we are offline. No probe
    // is attempted in that case, even if a stale HTTP error was captured.
    var navigatorRef = input.navigator || root.navigator;
    if (navigatorRef && navigatorRef.onLine === false) {
      return { kind: "offline", message: MESSAGES.offlineNow };
    }

    var status = Number(input.status || 0);
    if (!status && input.response && input.response.status) status = Number(input.response.status);
    if (!status && input.error && input.error.status) status = Number(input.error.status);
    if (status >= 400 && status < 600) {
      if (status === 429) {
        return { kind: "rate_limited", message: MESSAGES.rateLimited, status: status };
      }
      var serverText = safeServerMessage(input.safeMessage);
      return {
        kind: "server_error",
        message: serverText || MESSAGES.serverError,
        status: status
      };
    }

    var err = input.error;
    if (isNetworkFailure(err)) {
      // Order required by the chat UX: internet probe first, then our own
      // /api/health. A no-cors 204 from gstatic resolves as an opaque response,
      // so reaching fetch's success path is enough to prove internet access.
      var internetOk = await probe(cacheBust(EXTERNAL_PROBE), {
        mode: "no-cors",
        cache: "no-store",
        timeoutMs: 2500,
        opaqueSuccess: true
      });
      if (!internetOk) {
        return { kind: "offline", message: MESSAGES.noInternet };
      }

      var healthUrl = input.healthUrl || "/api/health";
      var healthOk = await probe(cacheBust(healthUrl), {
        mode: "cors",
        cache: "no-store",
        timeoutMs: 3500
      });
      if (!healthOk) {
        return { kind: "server_down", message: MESSAGES.serverDown };
      }

      if (isAbortError(err)) {
        return { kind: "timeout", message: MESSAGES.timeout };
      }
      return { kind: "interrupted", message: MESSAGES.interrupted };
    }

    var otherText = safeServerMessage(input.safeMessage || (err && err.message));
    return { kind: "server_error", message: otherText || MESSAGES.serverError };
  }

  function storeRetryContext(context) {
    var id = "vmerr-" + (++retrySeq) + "-" + now().toString(36);
    retryContexts[id] = context || {};
    return id;
  }

  function getRetryContext(id) {
    return retryContexts[String(id || "")] || null;
  }

  function clearRetryContext(id) {
    try { delete retryContexts[String(id || "")]; } catch (e) { }
  }

  var ERROR_ICON_SVG = '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" ' +
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" ' +
    'aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"></path>' +
    '<path d="M12 9v4"></path><path d="M12 17h.01"></path></svg>';

  function renderErrorBubble(options) {
    options = options || {};
    var doc = options.document || root.document;
    var container = options.container || (doc && doc.getElementById ? doc.getElementById("messages") : null);
    if (!doc || !container || typeof doc.createElement !== "function") return null;

    var oldWrapper = options.replaceWrapper || null;
    if (oldWrapper && oldWrapper.parentNode) {
      try { oldWrapper.parentNode.removeChild(oldWrapper); } catch (e) { }
    }

    var context = {
      // `message` is the exact user prompt to retry; `errorMessage` is only
      // displayed in the bubble and is never re-sent to the model.
      message: String(options.prompt == null ? "" : options.prompt),
      prompt: String(options.prompt == null ? "" : options.prompt),
      errorMessage: String(options.message == null ? "" : options.message),
      displayMessage: String(options.displayMessage == null ? "" : options.displayMessage),
      persona: options.persona || "",
      chatId: options.chatId || "",
      requestContext: options.requestContext || "",
      confirmGeneration: !!options.confirmGeneration,
      attachments: options.attachments || []
    };
    var retryId = storeRetryContext(context);

    var wrapper = doc.createElement("div");
    wrapper.className = "assistant-message vm-chat-request-error";
    wrapper.isError = true;
    if (wrapper.dataset) {
      wrapper.dataset.isError = "true";
      wrapper.dataset.vmErrorKind = String(options.kind || "server_error");
      wrapper.dataset.vmErrorId = retryId;
    } else if (typeof wrapper.setAttribute === "function") {
      wrapper.setAttribute("data-is-error", "true");
      wrapper.setAttribute("data-vm-error-id", retryId);
    }

    var bubble = doc.createElement("div");
    bubble.className = "bubble vm-chat-error-bubble";

    var icon = doc.createElement("span");
    icon.className = "vm-chat-error-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.innerHTML = ERROR_ICON_SVG;

    var text = doc.createElement("span");
    text.className = "vm-chat-error-text";
    text.textContent = context.errorMessage || MESSAGES.serverError;

    var retryBtn = doc.createElement("button");
    retryBtn.type = "button";
    retryBtn.className = "vm-chat-error-retry";
    retryBtn.textContent = "Retry";
    retryBtn.setAttribute("aria-label", "Retry request");
    retryBtn.onclick = function (event) {
      if (event) {
        if (event.preventDefault) event.preventDefault();
        if (event.stopPropagation) event.stopPropagation();
      }
      if (retryBtn.disabled) return;
      retryBtn.disabled = true;
      var handler = options.onRetry || root.VMRetryFailedChatRequest;
      if (typeof handler === "function") {
        handler(wrapper, getRetryContext(retryId) || context);
      }
    };

    bubble.appendChild(icon);
    bubble.appendChild(text);
    bubble.appendChild(retryBtn);
    wrapper.appendChild(bubble);
    container.appendChild(wrapper);
    try { container.scrollTop = container.scrollHeight; } catch (e) { }
    return { wrapper: wrapper, bubble: bubble, retryId: retryId };
  }

  root.VMChatErrors = {
    MESSAGES: MESSAGES,
    classifyChatRequestFailure: classifyChatRequestFailure,
    renderErrorBubble: renderErrorBubble,
    getRetryContext: getRetryContext,
    clearRetryContext: clearRetryContext
  };

  if (typeof module !== "undefined" && module && module.exports) {
    module.exports = root.VMChatErrors;
  }
})(typeof window !== "undefined" ? window : globalThis);
