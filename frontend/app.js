"use strict";

// Mismo origen: CloudFront retira /api y añade el stage configurado al llegar al origen.
const API_URL = "/api";
const REQUEST_TIMEOUT_MS = 20000;

const registerForm = document.getElementById("register-form");
const lookupForm = document.getElementById("lookup-form");
const registerFields = document.getElementById("register-fields");
const lookupFields = document.getElementById("lookup-fields");
const registerButton = document.getElementById("register-button");
const lookupButton = document.getElementById("lookup-button");
const registerStatus = document.getElementById("register-status");
const lookupStatus = document.getElementById("lookup-status");
const serviceIdInput = document.getElementById("servicio-id");
const serviceResult = document.getElementById("service-result");
const registrationInputs = ["cliente", "sede-id", "equipo", "descripcion", "numero-serie", "fecha-recepcion"].map((id) => document.getElementById(id));

function configuredApiUrl() {
  try {
    const url = new URL(API_URL, window.location.origin);
    if (url.protocol !== "https:" || url.search || url.hash || url.username || url.password) return null;
    return url.href.replace(/\/+$/u, "");
  } catch {
    return null;
  }
}

const apiBase = configuredApiUrl();
document.getElementById("api-notice").hidden = Boolean(apiBase && window.ServitechAuth?.configured);

function syncSession() {
  const active = Boolean(window.ServitechAuth?.isSignedIn());
  registerForm.hidden = !active || !window.ServitechAuth.roles().includes("Cliente");
  registerFields.disabled = !active;
  closeRealtime();
  updateRoleControls();
  lookupFields.disabled = !active;
  if (!active) {
    clearService();
    serviceResult.hidden = true;
    serviceResult.querySelectorAll("dd").forEach((element) => { element.textContent = ""; });
    registerForm.reset();
    lookupForm.reset();
    registerStatus.textContent = "";
    lookupStatus.textContent = "";
  } else if (activeServiceId) {
    openRealtime(activeServiceId);
  }
}
window.addEventListener("servitech-auth-change", syncSession);
// Initial session synchronization runs after realtime state initialization.

function showStatus(element, message, state = "error") {
  element.textContent = message;
  element.dataset.state = state;
}

function requireApi(status) {
  if (apiBase) return true;
  showStatus(status, "La API aún no está configurada. El equipo debe completar la conexión antes de continuar.");
  return false;
}

function setLoading(form, fields, button, loading, idleText, loadingText) {
  fields.disabled = loading || !window.ServitechAuth?.isSignedIn();
  form.setAttribute("aria-busy", String(loading));
  button.textContent = loading ? loadingText : idleText;
}

function validId(value) {
  return Number.isSafeInteger(value) && value > 0;
}

async function request(path, options = {}) {
  const auth = window.ServitechAuth;
  if (!auth) throw Object.assign(new Error("Inicia sesión para continuar."), { code: "AUTH_REQUIRED" });
  const token = await auth.getToken();
  const epoch = auth.epoch();
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(`${apiBase}${path}`, {
      ...options,
      headers: { Accept: "application/json", ...options.headers, Authorization: token },
      cache: "no-store",
      credentials: "omit",
      signal: controller.signal,
    });
    // API Gateway entrega el body JSON directamente, sin envolverlo en statusCode/body.
    const body = await response.json().catch(() => null);
    if (epoch !== auth.epoch()) throw Object.assign(new Error("La sesión cambió."), { code: "AUTH_REQUIRED" });
    if (response.status === 401) throw Object.assign(new Error("La sesión fue rechazada. Vuelve a iniciar sesión."), { code: "AUTH_REQUIRED" });
    return { status: response.status, body };
  } finally {
    clearTimeout(timeout);
  }
}

for (const input of [...registrationInputs, serviceIdInput]) {
  input.addEventListener("input", () => input.setCustomValidity(""));
}

registerForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (registerFields.disabled) return;

  for (const input of registrationInputs) {
    // Conserva los saltos de línea de la descripción; normaliza espacios horizontales.
    input.value = input.value.trim().replace(/[^\S\r\n]+/gu, " ");
    input.setCustomValidity(input.value ? "" : "Completa este campo con texto.");
  }
  if (!registerForm.reportValidity() || !requireApi(registerStatus)) return;

  const payload = Object.fromEntries(registrationInputs.map((input) => [input.name, input.value]));
  payload.fecha_recepcion = new Date(payload.fecha_recepcion).toISOString();
  setLoading(registerForm, registerFields, registerButton, true, "Registrar servicio", "Registrando…");
  showStatus(registerStatus, "Registrando el servicio…", "loading");

  try {
    const { status, body } = await request("/servicios", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (status === 201) {
      if (!validId(body?.id)) {
        showStatus(registerStatus, "La API confirmó el registro, pero no devolvió un ID válido. Consulta con el equipo antes de repetir el envío.");
        return;
      }
      showStatus(registerStatus, `Servicio registrado correctamente. ID: ${body.id}. Guarda este número para consultarlo.`, "success");
      registerForm.reset();
      serviceIdInput.value = String(body.id);
      serviceIdInput.setCustomValidity("");
    } else if (status === 400) {
      showStatus(registerStatus, typeof body?.message === "string" ? body.message : "Revisa los datos del servicio e inténtalo de nuevo.");
    } else if (status === 500) {
      showStatus(registerStatus, "El servidor no pudo registrar el servicio. Inténtalo de nuevo más tarde.");
    } else {
      showStatus(registerStatus, `No se pudo confirmar el registro (HTTP ${status}). Consulta con el equipo antes de repetir el envío.`);
    }
  } catch (error) {
    if (error.code === "AUTH_REQUIRED") {
      showStatus(registerStatus, error.message);
      return;
    }
    const reason = error.name === "AbortError" ? "La API tardó demasiado en responder." : "No se pudo conectar con la API.";
    showStatus(registerStatus, `${reason} No se pudo confirmar el registro; verifica con el equipo si se guardó antes de repetir el envío.`);
  } finally {
    setLoading(registerForm, registerFields, registerButton, false, "Registrar servicio", "Registrando…");
  }
});

lookupForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (lookupFields.disabled) return;
  closeRealtime();
  activeServiceId = null;
  serviceResult.hidden = true;
  serviceIdInput.value = serviceIdInput.value.trim();
  const id = Number(serviceIdInput.value);
  serviceIdInput.setCustomValidity(/^\d+$/u.test(serviceIdInput.value) && validId(id) ? "" : "Ingresa un ID entero positivo.");
  if (!lookupForm.reportValidity() || !requireApi(lookupStatus)) return;

  setLoading(lookupForm, lookupFields, lookupButton, true, "Consultar", "Consultando…");
  showStatus(lookupStatus, "Consultando el servicio…", "loading");

  try {
    const { status, body } = await request(`/servicios/${id}`);
    if (status === 200) {
      const textFields = ["cliente", "equipo", "descripcion", "fecha_registro"];
      if (!validId(body?.id) || body.id !== id || !textFields.every((field) => typeof body[field] === "string")) {
        showStatus(lookupStatus, "La API devolvió datos incompletos o inválidos para este servicio.");
        return;
      }
      for (const field of ["id", ...textFields, "numero_serie", "fecha_recepcion", "diagnostico", "tratamiento", "presupuesto", "estado", "version", "sede_id"]) {
        document.getElementById(`result-${field}`).textContent = String(body[field] ?? "Pendiente");
      }
      serviceResult.hidden = false;
      activeServiceId = id;
      updateRoleControls();
      openRealtime(id);
      showStatus(lookupStatus, "Servicio encontrado. Los datos se muestran a continuación.", "success");
    } else if (status === 404) {
      showStatus(lookupStatus, "No se encontró un servicio con ese ID.");
    } else if (status === 400) {
      showStatus(lookupStatus, "La API rechazó el ID. Ingresa un entero positivo válido.");
    } else if (status === 500) {
      showStatus(lookupStatus, "El servidor no pudo consultar el servicio. Inténtalo de nuevo más tarde.");
    } else {
      showStatus(lookupStatus, `No se pudo consultar el servicio (HTTP ${status}). Inténtalo de nuevo más tarde.`);
    }
  } catch (error) {
    if (error.code === "AUTH_REQUIRED") {
      showStatus(lookupStatus, error.message);
      return;
    }
    showStatus(lookupStatus, error.name === "AbortError" ? "La API tardó demasiado en responder. Inténtalo de nuevo." : "No se pudo conectar con la API. Revisa tu conexión o consulta con el equipo.");
  } finally {
    setLoading(lookupForm, lookupFields, lookupButton, false, "Consultar", "Consultando…");
  }
});

let activeServiceId = null;
let socket = null;
let realtimeTimer = null;
let heartbeatTimer = null;
let realtimeGeneration = 0;
let reconnectAttempts = 0;
const seenEvents = new Set();
const operationStatus = document.getElementById("operation-status");
const realtimeStatus = document.getElementById("realtime-status");

function updateRoleControls() {
  const roles = window.ServitechAuth?.roles() || [];
  const staff = roles.includes("Técnico") || roles.includes("Administrador");
  document.getElementById("diagnosis-form").hidden = !staff;
  document.getElementById("state-form").hidden = !staff;
  for (const name of ["diagnosis", "state", "upload", "download"]) {
    document.getElementById(`${name}-fields`).disabled = !window.ServitechAuth?.isSignedIn();
  }
}

function closeRealtime() {
  realtimeGeneration += 1;
  clearTimeout(realtimeTimer);
  clearTimeout(heartbeatTimer);
  if (socket) { socket.onclose = null; socket.close(); socket = null; }
}

function clearService() {
  closeRealtime();
  activeServiceId = null;
  serviceResult.hidden = true;
  for (const name of ["diagnosis", "state", "upload", "download"]) document.getElementById(`${name}-form`).reset();
  serviceResult.querySelectorAll("dd").forEach((element) => { element.textContent = ""; });
}

async function refreshService(id) {
  const { status, body } = await request(`/servicios/${id}`);
  if (activeServiceId !== id) return false;
  if (status === 403 || status === 404) {
    clearService();
    showStatus(lookupStatus, "El servicio ya no está disponible para esta sesión.");
    return false;
  }
  if (status !== 200) throw new Error("No se pudo renovar el acceso al servicio.");
  serviceResult.querySelectorAll("dd[id^='result-']").forEach((element) => {
    const field = element.id.slice(7);
    element.textContent = String(body[field] ?? "Pendiente");
  });
  return true;
}

function openRealtime(id) {
  closeRealtime();
  const generation = realtimeGeneration;
  const current = () => generation === realtimeGeneration && activeServiceId === id && window.ServitechAuth.isSignedIn();
  const schedule = (delay) => {
    if (current()) realtimeTimer = setTimeout(connect, delay);
  };
  async function connect() {
    if (!current() || document.hidden) return;
    try {
      // Revalidar permisos y renovar Cognito antes de cada conexión.
      if (!await refreshService(id) || !current()) return;
      const token = await window.ServitechAuth.getToken();
      if (!current()) return;
      const url = new URL(window.SERVITECH_CONFIG.graphqlUrl);
      if (url.protocol !== "https:" || !/\.appsync-api\.[a-z0-9-]+\.amazonaws\.com$/u.test(url.hostname)) throw new Error("Endpoint de tiempo real inválido.");
      const authorization = { host: url.hostname, Authorization: token };
      url.protocol = "wss:";
      url.hostname = url.hostname.replace("appsync-api", "appsync-realtime-api");
      const encodedAuth = btoa(JSON.stringify(authorization)).replace(/\+/gu, "-").replace(/\//gu, "_").replace(/=+$/u, "");
      const ws = new WebSocket(url, ["graphql-ws", `header-${encodedAuth}`]);
      socket = ws;
      let acknowledged = false;
      const watchdog = (ms) => {
        clearTimeout(heartbeatTimer);
        heartbeatTimer = setTimeout(() => ws.close(), ms);
      };
      watchdog(15000);
      ws.onopen = () => { if (current()) ws.send(JSON.stringify({ type: "connection_init" })); else ws.close(); };
      ws.onmessage = async ({ data }) => {
        if (!current()) return ws.close();
        try {
          const message = JSON.parse(data);
          if (message.type === "connection_ack") {
            acknowledged = true;
            reconnectAttempts = 0;
            watchdog(Math.min(Number(message.payload?.connectionTimeoutMs) || 300000, 300000));
            ws.send(JSON.stringify({
              id: "estado", type: "start", payload: {
                data: JSON.stringify({ query: "subscription Estado($id: ID!) { onEstadoActualizado(servicioId: $id) { eventId servicioId version estado } }", variables: { id: String(id) } }),
                extensions: { authorization },
              },
            }));
            // Reconectar con JWT renovado y permisos releídos, incluso si no hay eventos.
            realtimeTimer = setTimeout(() => { if (current()) openRealtime(id); }, 60000);
          } else if (message.type === "ka") {
            watchdog(300000);
          } else if (message.type === "start_ack") {
            showStatus(realtimeStatus, "Actualizaciones en tiempo real conectadas.", "success");
          } else if (message.type === "data") {
            const change = message.payload?.data?.onEstadoActualizado;
            if (!change || change.servicioId !== String(id) || seenEvents.has(change.eventId)) return;
            seenEvents.add(change.eventId);
            if (seenEvents.size > 100) seenEvents.delete(seenEvents.values().next().value);
            await refreshService(id);
          } else if (["error", "connection_error", "complete"].includes(message.type)) ws.close();
        } catch { ws.close(); }
      };
      ws.onerror = () => ws.close();
      ws.onclose = () => {
        if (!current()) return;
        clearTimeout(realtimeTimer);
        clearTimeout(heartbeatTimer);
        showStatus(realtimeStatus, acknowledged ? "Conexión interrumpida. Reconectando…" : "Tiempo real pendiente. Puedes volver a consultar el servicio.");
        schedule(Math.min(30000, 1000 * 2 ** Math.min(reconnectAttempts++, 5)) + Math.random() * 500);
      };
    } catch (error) {
      if (error.code === "AUTH_REQUIRED") { clearService(); return; }
      if (current()) { showStatus(realtimeStatus, "No se pudo renovar la conexión. Reintentando…"); schedule(30000); }
    }
  }
  connect();
}

window.addEventListener("pagehide", closeRealtime);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) closeRealtime();
  else if (activeServiceId) openRealtime(activeServiceId);
});

async function runOperation(name, action) {
  if (!activeServiceId || !window.ServitechAuth.isSignedIn()) return;
  const fields = document.getElementById(`${name}-fields`);
  const id = activeServiceId;
  fields.disabled = true;
  showStatus(operationStatus, "Procesando…", "loading");
  try {
    await action(id);
    if (id === activeServiceId) await refreshService(id);
  } catch (error) {
    if (error.code === "AUTH_REQUIRED") clearService();
    showStatus(operationStatus, error.message || "No se pudo completar la operación.");
  } finally { updateRoleControls(); }
}

async function apiOperation(id, action, payload, method = "PATCH") {
  const result = await request(`/servicios/${id}/${action}`, {
    method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  if (![200, 202].includes(result.status)) {
    if ([403, 404].includes(result.status)) clearService();
    throw new Error(result.body?.message || `Operación rechazada (HTTP ${result.status}).`);
  }
  return result.body;
}

document.getElementById("diagnosis-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const payload = Object.fromEntries(new FormData(event.target).entries());
  for (const key of Object.keys(payload)) if (!payload[key].trim()) delete payload[key];
  if (!Object.keys(payload).length) return showStatus(operationStatus, "Completa al menos un campo.");
  runOperation("diagnosis", async (id) => {
    await apiOperation(id, "diagnostico", payload);
    showStatus(operationStatus, "Diagnóstico guardado.", "success");
  });
});
document.getElementById("state-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const estado = document.getElementById("estado").value.trim();
  runOperation("state", async (id) => {
    const result = await apiOperation(id, "estado", { estado });
    showStatus(operationStatus, result.message, "success");
  });
});

document.getElementById("upload-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const file = document.getElementById("evidence-file").files[0];
  if (!file || !["image/jpeg", "image/png", "application/pdf"].includes(file.type)) return;
  runOperation("upload", async (id) => {
    const epoch = window.ServitechAuth.epoch();
    const signed = await apiOperation(id, "evidencias", { accion: "subir", tipo: file.type }, "POST");
    const result = await fetch(signed.url, { method: "PUT", headers: signed.headers, body: file, credentials: "omit", referrerPolicy: "no-referrer" });
    if (!result.ok) throw new Error("No se confirmó la carga. Conserva la clave y verifica antes de repetir.");
    if (epoch !== window.ServitechAuth.epoch() || id !== activeServiceId) return;
    document.getElementById("evidence-key").value = signed.clave;
    showStatus(operationStatus, `Evidencia guardada. Conserva esta clave: ${signed.clave}`, "success");
  });
});
document.getElementById("download-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const clave = document.getElementById("evidence-key").value.trim();
  runOperation("download", async (id) => {
    const epoch = window.ServitechAuth.epoch();
    const signed = await apiOperation(id, "evidencias", { accion: "descargar", clave }, "POST");
    const result = await fetch(signed.url, { credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store" });
    if (!result.ok) throw new Error("No se pudo descargar la evidencia.");
    const blob = await result.blob();
    if (epoch !== window.ServitechAuth.epoch() || id !== activeServiceId) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = clave.split("/").pop(); link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showStatus(operationStatus, "Evidencia descargada.", "success");
  });
});
syncSession();
