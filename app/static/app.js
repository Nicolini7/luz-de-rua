const $ = (selector, root = document) => root.querySelector(selector);
const clone = id => document.getElementById(id).content.cloneNode(true);
const currency = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
const price = cents => currency.format(cents / 100);
const dates = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" });

const editorial = {
  "luz-natural": ["luz", "Observe como a direção do sol transforma texturas, sombras e contrastes."],
  "fotografia-de-rua": ["rua", "Exercite a observação e encontre histórias no movimento das ruas."],
  "composicao": ["composicao", "Use linhas, planos e enquadramentos para fotografar a arquitetura da cidade."],
};
const statuses = {
  processing: ["Em processamento", "A criação está em análise. Atualize o status desta inscrição antes de iniciar outra."],
  pending: ["Aguardando pagamento", "O pagamento está pendente."],
  paid: ["Pagamento confirmado", "Sua inscrição está confirmada."],
  failed: ["Pagamento recusado", "O pagamento desta inscrição foi recusado."],
  cancelled: ["Pagamento cancelado", "Esta inscrição foi cancelada."],
  expired: ["Pagamento expirado", "O prazo para concluir este pagamento terminou."],
  refunded: ["Pagamento reembolsado", "O valor desta inscrição foi reembolsado."],
};
const panel = $("#panel");
const body = $("#panel-body");
const close = $("#close-panel");
let config = null;
let ready;
let view = 0;
let mutating = false;

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      credentials: "same-origin",
      signal: AbortSignal.timeout(35000),
      ...options,
    });
  } catch {
    throw new Error("A conexão foi interrompida. Tente novamente ou consulte Minhas inscrições.");
  }
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error("O servidor está indisponível. Tente novamente em instantes.");
  }
  if (!response.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : "Não foi possível concluir a solicitação.");
  }
  return data;
}

function showError(error) {
  const element = $("#panel-error");
  element.textContent = error.message;
  element.hidden = false;
}
function resetFeedback() {
  $("#panel-error").hidden = true;
  $("#panel-feedback").textContent = "";
}
function openView(title) {
  view += 1;
  body.replaceChildren();
  resetFeedback();
  $("#panel-title").textContent = title;
  if (!panel.open) panel.showModal();
  $("#panel-title").focus();
  panel.scrollTop = 0;
  return view;
}
const isCurrent = token => panel.open && token === view;
function paragraph(text, className) {
  const p = document.createElement("p");
  p.className = className;
  p.textContent = text;
  return p;
}
function button(text, kind, handler) {
  const control = document.createElement("button");
  control.type = "button";
  control.className = "button " + kind;
  control.textContent = text;
  control.addEventListener("click", handler);
  return control;
}
function modeLabel(mode) {
  return mode === "demo" ? "Simulação local" : "Sandbox Pagsmile";
}

const photoButtons = [...document.querySelectorAll(".photo-rail button")];
function selectPhoto(button) {
  photoButtons.forEach(photo => photo.setAttribute("aria-pressed", String(photo === button)));
  const position = photoButtons.indexOf(button) + 1;
  $("#photo-index").textContent = [position, photoButtons.length].map(n => String(n).padStart(2, "0")).join(" / ");
  $("#photo-caption").textContent = button.dataset.caption;
  const target = "oficina-" + button.dataset.workshop;
  $("#gallery-link").href = document.getElementById(target) ? "#" + target : "#oficinas";
}
photoButtons.forEach((button, index) => {
  button.addEventListener("click", () => selectPhoto(button));
  button.addEventListener("focus", () => selectPhoto(button));
  button.addEventListener("pointermove", event => {
    if (event.pointerType === "mouse" && button.getAttribute("aria-pressed") === "false") selectPhoto(button);
  });
  button.addEventListener("keydown", event => {
    const last = photoButtons.length - 1;
    const next = {
      ArrowRight: (index + 1) % photoButtons.length,
      ArrowLeft: (index + last) % photoButtons.length,
      Home: 0,
      End: last,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    photoButtons[next].focus();
  });
});

async function loadCatalog() {
  $("#retry-catalog").hidden = true;
  $("#catalog-notice").hidden = false;
  $("#catalog-notice").textContent = "Carregando oficinas…";
  try {
    // Bootstrap the same-origin session before any other request can set its cookie.
    config = await request("/api/config");
    const workshops = await request("/api/workshops");
    const catalog = $("#catalog");
    catalog.replaceChildren();
    workshops.forEach(workshop => {
      const card = clone("card-template");
      const article = $(".workshop", card);
      article.id = "oficina-" + workshop.id;
      article.tabIndex = -1;
      const [photo, description] = editorial[workshop.id] ?? ["rua", ""];
      $(".card-photo", card).dataset.photo = photo;
      $("img", card).src = "/static/images/" + photo + ".webp";
      $("h3", card).textContent = workshop.title;
      $("p", card).textContent = description;
      $("strong", card).textContent = price(workshop.amount_cents);
      const enroll = $("button", card);
      enroll.setAttribute("aria-label", "Inscrever-se em " + workshop.title);
      enroll.addEventListener("click", () => openEnrollment(workshop));
      catalog.append(card);
    });
    selectPhoto($(".photo-rail [aria-pressed=true]"));
    const count = $("#workshop-count");
    count.textContent = workshops.length + (workshops.length === 1 ? " oficina" : " oficinas");
    count.hidden = false;
    $("#catalog-notice").textContent = workshops.length ? "" : "A programação está vazia no momento.";
    $("#catalog-notice").hidden = workshops.length > 0;
  } catch (error) {
    $("#catalog-notice").textContent = error.message;
    $("#retry-catalog").hidden = false;
  }
}

// A retry after a lost response, even across a reload, must reuse the key.
// Session storage holds only a digest and a random UUID.
const inMemoryAttempts = new Map();
function newKey() {
  if (crypto.randomUUID) return crypto.randomUUID();
  // getRandomValues is also available for a phone on a local HTTP network.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}
async function attemptFor(payload) {
  const serialized = JSON.stringify(payload);
  if (!crypto.subtle) {
    const value = inMemoryAttempts.get(serialized) ?? newKey();
    inMemoryAttempts.set(serialized, value);
    return { value, clear: () => inMemoryAttempts.delete(serialized) };
  }
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(serialized));
  const key = "luz.attempt." + Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, "0")).join("");
  let value = inMemoryAttempts.get(key);
  try { value ??= sessionStorage.getItem(key); } catch { /* Storage may be disabled. */ }
  value ??= newKey();
  inMemoryAttempts.set(key, value);
  try { sessionStorage.setItem(key, value); } catch { /* In-memory retry remains available. */ }
  return { value, clear() {
    inMemoryAttempts.delete(key);
    try { sessionStorage.removeItem(key); } catch { /* No persistent entry. */ }
  } };
}

async function mutate(work, message) {
  if (mutating) return;
  const token = view;
  mutating = true;
  resetFeedback();
  const controls = [...panel.querySelectorAll("button, input")];
  controls.forEach(control => { control.disabled = true; });
  $("#panel-feedback").textContent = message;
  try {
    await work();
  } catch (error) {
    if (isCurrent(token)) showError(error);
  } finally {
    mutating = false;
    controls.forEach(control => { control.disabled = false; });
    if (isCurrent(token)) $("#panel-feedback").textContent = "";
  }
}

function openEnrollment(workshop) {
  openView("Inscrição");
  const content = clone("enrollment-template");
  $("[data-workshop]", content).textContent = workshop.title;
  $("[data-amount]", content).textContent = price(workshop.amount_cents);
  $("[data-mode]", content).textContent = config.mode === "demo"
    ? "Simulação local. Você poderá testar o resultado do pagamento sem movimentar dinheiro."
    : "Sandbox Pagsmile. Use dados fictícios para testar o pagamento.";
  $("form", content).addEventListener("submit", event => {
    event.preventDefault();
    // Snapshot the form before disabling fields; disabled inputs are excluded from FormData.
    const form = new FormData(event.currentTarget);
    const payload = {
      workshop_id: workshop.id,
      customer_name: form.get("customer_name").trim(),
      customer_email: form.get("customer_email").trim(),
    };
    mutate(async () => {
      const attempt = await attemptFor(payload);
      const payment = await request("/api/payments", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": attempt.value },
        body: JSON.stringify(payload),
      });
      attempt.clear();
      renderPayment(payment);
    }, "Criando inscrição…");
  });
  body.append(content);
}

function setStatus(element, payment) {
  element.dataset.status = payment.status;
  element.textContent = statuses[payment.status]?.[0] ?? "Status desconhecido";
}
function checkoutLink(value) {
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password) return null;
    const link = document.createElement("a");
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.className = "button dark";
    link.textContent = "Abrir checkout de teste";
    link.setAttribute("aria-label", "Abrir checkout de teste em nova aba");
    return link;
  } catch { return null; }
}

function renderPayment(payment) {
  openView("Detalhes da inscrição");
  const content = clone("payment-template");
  $("[data-workshop]", content).textContent = payment.workshop_title;
  $("[data-amount]", content).textContent = price(payment.amount_cents);
  $("[data-mode]", content).textContent = modeLabel(payment.mode);
  $("[data-id]", content).textContent = payment.id;
  $("[data-created]", content).textContent = dates.format(new Date(payment.created_at));
  setStatus($("[data-state]", content), payment);
  const message = $("[data-message]", content);
  message.textContent = payment.message ?? statuses[payment.status]?.[1] ?? "Consulte o status novamente.";
  const actions = $("[data-actions]", content);
  const path = "/api/payments/" + encodeURIComponent(payment.id);

  if (payment.mode === "demo" && config.mode === "demo" && payment.status === "pending") {
    message.textContent = "Escolha um resultado para testar esta inscrição na simulação local.";
    for (const [status, label, kind] of [
      ["paid", "Simular aprovação", "dark"], ["failed", "Simular recusa", "outline"],
    ]) {
      actions.append(button(label, kind, () => mutate(async () => {
        renderPayment(await request(path + "/simulate", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status }),
        }));
      }, "Aplicando simulação…")));
    }
  }
  if (config.mode === payment.mode && payment.status === "pending" && payment.mode === "sandbox") {
    const link = checkoutLink(payment.checkout_url);
    if (link) {
      actions.append(link);
      message.textContent = "Conclua o pagamento no checkout de testes e volte para atualizar o status.";
    } else {
      message.textContent = "O gateway registrou o pedido, mas o link do checkout está indisponível. Guarde a referência e acompanhe o status aqui.";
    }
  }
  if (config.mode !== payment.mode) {
    message.textContent = "Inscrição de outro ambiente. Para consultá-la no modo de origem, reative " + modeLabel(payment.mode) + ".";
  }
  if (config.mode === payment.mode && (payment.mode === "sandbox" || payment.status === "processing")) {
    actions.append(button("Atualizar status", "outline", () => mutate(async () => {
      renderPayment(await request(path + "/refresh", {method: "POST"}));
      $("#panel-feedback").textContent = "Status atualizado.";
    }, "Consultando o pagamento…")));
  }
  $("[data-history]", content).addEventListener("click", openHistory);
  body.append(content);
}

async function openDetails(id) {
  const token = openView("Detalhes da inscrição");
  $("#panel-feedback").textContent = "Carregando inscrição…";
  try {
    const payment = await request("/api/payments/" + encodeURIComponent(id));
    if (isCurrent(token)) renderPayment(payment);
  } catch (error) {
    if (!isCurrent(token)) return;
    $("#panel-feedback").textContent = "";
    body.append(button("Voltar às inscrições", "outline", openHistory));
    showError(error);
  }
}
async function openHistory() {
  const token = openView("Minhas inscrições");
  body.append(paragraph("Inscrições feitas neste navegador.", "history-intro"));
  $("#panel-feedback").textContent = "Carregando inscrições…";
  try {
    await ready;
    if (!config) config = await request("/api/config");
    const list = await request("/api/payments");
    if (!isCurrent(token)) return;
    $("#panel-feedback").textContent = "";
    if (!list.length) {
      body.append(paragraph("Você ainda não fez uma inscrição.", "empty"));
      body.append(button("Explorar oficinas", "dark", () => {
        panel.close();
        document.querySelector("#oficinas").scrollIntoView();
        document.querySelector(".enroll")?.focus({ preventScroll: true });
      }));
      return;
    }
    const items = document.createElement("ul");
    items.className = "history-list";
    for (const payment of list) {
      const item = clone("history-item-template");
      $("[data-workshop]", item).textContent = payment.workshop_title;
      $("[data-amount]", item).textContent = price(payment.amount_cents);
      setStatus($("[data-state]", item), payment);
      const details = $("button", item);
      details.setAttribute("aria-label", "Ver detalhes de " + payment.workshop_title);
      details.addEventListener("click", () => openDetails(payment.id));
      items.append(item);
    }
    body.append(items);
  } catch (error) {
    if (!isCurrent(token)) return;
    $("#panel-feedback").textContent = "";
    body.append(button("Tentar novamente", "outline", openHistory));
    showError(error);
  }
}

close.addEventListener("click", () => panel.close());
panel.addEventListener("cancel", event => { if (mutating) event.preventDefault(); });
panel.addEventListener("click", event => {
  if (event.target !== panel || mutating) return;
  const box = panel.getBoundingClientRect();
  if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) {
    panel.close();
  }
});
$("#open-history").addEventListener("click", openHistory);
$("#retry-catalog").addEventListener("click", () => { ready = loadCatalog(); });
ready = loadCatalog();
