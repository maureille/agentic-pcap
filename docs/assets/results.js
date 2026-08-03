const detectionResults = [
  {
    group: "local",
    name: "Qwen 3.5 9B, disabled",
    low: { counts: [35, 31, 3, 63], p: 92.1, r: 53.0, f1: 67.3, a: 74.2, e: 48.5 },
    high: { counts: [12, 54, 4, 62], p: 75.0, r: 18.2, f1: 29.3, a: 56.1, e: 10.6 },
  },
  {
    group: "local",
    name: "Qwen 3.5 9B, enabled",
    low: { counts: [30, 36, 4, 62], p: 88.2, r: 45.5, f1: 60.0, a: 69.7, e: 34.8 },
    high: { counts: [7, 59, 4, 62], p: 63.6, r: 10.6, f1: 18.2, a: 52.3, e: 6.1 },
  },
  {
    group: "local",
    name: "Gemma 4 12B IT, disabled",
    low: { counts: [51, 15, 23, 43], p: 68.9, r: 77.3, f1: 72.9, a: 71.2, e: 34.8 },
    high: { counts: [57, 9, 56, 10], p: 50.4, r: 86.4, f1: 63.7, a: 50.8, e: 28.8 },
  },
  {
    group: "local",
    name: "Gemma 4 12B IT, enabled",
    low: { counts: [65, 1, 44, 22], p: 59.6, r: 98.5, f1: 74.3, a: 65.9, e: 84.8 },
    high: { counts: [65, 1, 64, 2], p: 50.4, r: 98.5, f1: 66.7, a: 50.8, e: 51.5 },
  },
  {
    group: "local",
    name: "Qwen 3.6 27B, disabled",
    low: { counts: [65, 1, 0, 66], p: 100.0, r: 98.5, f1: 99.2, a: 99.2, e: 90.9 },
    high: { counts: [51, 15, 5, 61], p: 91.1, r: 77.3, f1: 83.6, a: 84.8, e: 72.7 },
  },
  {
    group: "local",
    name: "Qwen 3.6 27B, enabled",
    low: { counts: [66, 0, 1, 65], p: 98.5, r: 100.0, f1: 99.2, a: 99.2, e: 98.5 },
    high: { counts: [43, 23, 0, 66], p: 100.0, r: 65.2, f1: 78.9, a: 82.6, e: 57.6 },
  },
  {
    group: "local",
    name: "Gemma 4 31B IT, disabled",
    low: { counts: [61, 5, 0, 66], p: 100.0, r: 92.4, f1: 96.1, a: 96.2, e: 83.3 },
    high: { counts: [41, 25, 1, 65], p: 97.6, r: 62.1, f1: 75.9, a: 80.3, e: 60.6 },
  },
  {
    group: "local",
    name: "Gemma 4 31B IT, enabled",
    low: { counts: [60, 6, 0, 66], p: 100.0, r: 90.9, f1: 95.2, a: 95.5, e: 87.9 },
    high: { counts: [42, 24, 2, 64], p: 95.5, r: 63.6, f1: 76.4, a: 80.3, e: 62.1 },
  },
  {
    group: "local",
    name: "Qwen 3.6 35B-A3B, disabled",
    low: { counts: [64, 2, 7, 59], p: 90.1, r: 97.0, f1: 93.4, a: 93.2, e: 90.9 },
    high: { counts: [50, 16, 18, 48], p: 73.5, r: 75.8, f1: 74.6, a: 74.2, e: 57.6 },
  },
  {
    group: "local",
    name: "Qwen 3.6 35B-A3B, enabled",
    low: { counts: [65, 1, 5, 61], p: 92.9, r: 98.5, f1: 95.6, a: 95.5, e: 92.4 },
    high: { counts: [47, 19, 28, 38], p: 62.7, r: 71.2, f1: 66.7, a: 64.4, e: 51.5 },
  },
  {
    group: "local",
    name: "gpt-oss-120b, default",
    low: { counts: [52, 14, 18, 48], p: 74.3, r: 78.8, f1: 76.5, a: 75.8, e: 43.9 },
    high: { counts: [57, 9, 53, 13], p: 51.8, r: 86.4, f1: 64.8, a: 53.0, e: 36.4 },
  },
  {
    group: "external",
    name: "Mistral Medium 3.5, effort none",
    low: { counts: [66, 0, 39, 27], p: 62.9, r: 100.0, f1: 77.2, a: 70.5, e: 74.2 },
    high: { counts: [63, 3, 55, 11], p: 53.4, r: 95.5, f1: 68.5, a: 56.1, e: 40.9 },
  },
  {
    group: "external",
    name: "Mistral Medium 3.5, effort high",
    low: { counts: [65, 1, 20, 46], p: 76.5, r: 98.5, f1: 86.1, a: 84.1, e: 87.9 },
    high: { counts: [55, 11, 54, 12], p: 50.5, r: 83.3, f1: 62.9, a: 50.8, e: 43.9 },
  },
  {
    group: "external",
    name: "DeepSeek V4 Flash, effort max",
    low: { counts: [66, 0, 24, 42], p: 73.3, r: 100.0, f1: 84.6, a: 81.8, e: 98.5 },
    high: { counts: [61, 5, 7, 59], p: 89.7, r: 92.4, f1: 91.0, a: 90.9, e: 92.4 },
  },
  {
    group: "external",
    name: "MiMo V2.5, effort high",
    low: { counts: [66, 0, 1, 65], p: 98.5, r: 100.0, f1: 99.2, a: 99.2, e: 100.0 },
    high: { counts: [45, 21, 1, 65], p: 97.8, r: 68.2, f1: 80.4, a: 83.3, e: 66.7 },
  },
  {
    group: "external",
    name: "MiniMax M3, default",
    low: { counts: [66, 0, 16, 50], p: 80.5, r: 100.0, f1: 89.2, a: 87.9, e: 100.0 },
    high: { counts: [59, 7, 0, 66], p: 100.0, r: 89.4, f1: 94.4, a: 94.7, e: 89.4 },
  },
  {
    group: "external",
    name: "GLM 5.2, default",
    low: { counts: [66, 0, 20, 46], p: 76.7, r: 100.0, f1: 86.8, a: 84.8, e: 100.0 },
    high: { counts: [65, 1, 6, 60], p: 91.5, r: 98.5, f1: 94.9, a: 94.7, e: 98.5 },
  },
  {
    group: "reference",
    name: "GPT-5.5, effort xhigh",
    low: { counts: [66, 0, 0, 66], p: 100.0, r: 100.0, f1: 100.0, a: 100.0, e: 100.0 },
    high: { counts: [66, 0, 0, 66], p: 100.0, r: 100.0, f1: 100.0, a: 100.0, e: 100.0 },
  },
];

const modelSizes = {
  "Qwen 3.5 9B, disabled": "9 / 9",
  "Qwen 3.5 9B, enabled": "9 / 9",
  "Gemma 4 12B IT, disabled": "11.95 / 11.95",
  "Gemma 4 12B IT, enabled": "11.95 / 11.95",
  "Qwen 3.6 27B, disabled": "27 / 27",
  "Qwen 3.6 27B, enabled": "27 / 27",
  "Gemma 4 31B IT, disabled": "30.7 / 30.7",
  "Gemma 4 31B IT, enabled": "30.7 / 30.7",
  "Qwen 3.6 35B-A3B, disabled": "35 / 3",
  "Qwen 3.6 35B-A3B, enabled": "35 / 3",
  "gpt-oss-120b, default": "117 / 5.1",
  "Mistral Medium 3.5, effort none": "128 / 128",
  "Mistral Medium 3.5, effort high": "128 / 128",
  "DeepSeek V4 Flash, effort max": "284 / 13",
  "MiMo V2.5, effort high": "310 / 15",
  "MiniMax M3, default": "≈428 / ≈23",
  "GLM 5.2, default": "744 / 40",
  "GPT-5.5, effort xhigh": "N/A",
};

const resourceResults = [
  { name: "Qwen 3.5 9B BF16 (disabled)", modelCalls: 8979, toolCalls: 13723, tokens: 356.1, generated: 1.6, cache: 337.3, other: 17.3 },
  { name: "Qwen 3.5 9B BF16 (enabled)", modelCalls: 5645, toolCalls: 11021, tokens: 176.2, generated: 3.2, cache: 160.2, other: 12.8 },
  { name: "Gemma 4 12B IT BF16 (disabled)", modelCalls: 2795, toolCalls: 2359, tokens: 97.1, generated: 0.4, cache: 75.2, other: 21.6 },
  { name: "Gemma 4 12B IT BF16 (enabled)", modelCalls: 7902, toolCalls: 7552, tokens: 523.4, generated: 7.2, cache: 484.4, other: 31.7 },
  { name: "Qwen 3.6 27B BF16 (disabled)", modelCalls: 6178, toolCalls: 11257, tokens: 199.5, generated: 1.6, cache: 186.7, other: 11.3 },
  { name: "Qwen 3.6 27B BF16 (enabled)", modelCalls: 3462, toolCalls: 8711, tokens: 112.1, generated: 6.0, cache: 95.4, other: 10.7 },
  { name: "Gemma 4 31B IT BF16 (disabled)", modelCalls: 3903, toolCalls: 3638, tokens: 97.5, generated: 0.3, cache: 87.0, other: 10.2 },
  { name: "Gemma 4 31B IT BF16 (enabled)", modelCalls: 3616, toolCalls: 3313, tokens: 92.7, generated: 1.9, cache: 80.9, other: 9.9 },
  { name: "Qwen 3.6 35B-A3B BF16 (disabled)", modelCalls: 12762, toolCalls: 20194, tokens: 552.1, generated: 2.8, cache: 532.5, other: 16.8 },
  { name: "Qwen 3.6 35B-A3B BF16 (enabled)", modelCalls: 6193, toolCalls: 15024, tokens: 218.2, generated: 14.4, cache: 190.6, other: 13.1 },
  { name: "gpt-oss-120b", modelCalls: 4324, toolCalls: 4059, tokens: 76.3, generated: 1.2, cache: 68.1, other: 7.0 },
  { name: "Mistral Medium 3.5 (effort none)", modelCalls: 8551, toolCalls: 8294, tokens: 237.2, generated: 0.9, cache: 226.0, other: 10.3 },
  { name: "Mistral Medium 3.5 (effort high)", modelCalls: 5709, toolCalls: 5752, tokens: 180.2, generated: 6.8, cache: 161.6, other: 11.7 },
  { name: "DeepSeek V4 Flash (effort max)", modelCalls: 4664, toolCalls: 11317, tokens: 187.7, generated: 3.1, cache: 170.5, other: 14.0 },
  { name: "MiMo V2.5 (effort high)", modelCalls: 6194, toolCalls: 10669, tokens: 220.2, generated: 3.1, cache: 202.6, other: 14.6 },
  { name: "MiniMax M3 (default)", modelCalls: 11595, toolCalls: 11615, tokens: 320.8, generated: 1.6, cache: 310.2, other: 8.9 },
  { name: "GLM 5.2 (default)", modelCalls: 5050, toolCalls: 5770, tokens: 133.3, generated: 5.5, cache: 119.8, other: 8.0 },
  { name: "GPT-5.5 (effort xhigh)", modelCalls: 4523, toolCalls: 4310, tokens: 182.1, generated: 2.1, cache: 158.5, other: 21.5 },
];

const costResults = [
  { name: "Mistral Medium 3.5 (effort none)", total: 56.13, session: 0.2126 },
  { name: "Mistral Medium 3.5 (effort high)", total: 92.92, session: 0.3520 },
  { name: "DeepSeek V4 Flash (effort max)", total: 3.32, session: 0.0126 },
  { name: "MiMo V2.5 (effort high)", total: 3.47, session: 0.0131 },
  { name: "MiniMax M3 (default)", total: 23.23, session: 0.0880 },
  { name: "GLM 5.2 (default)", total: 66.66, session: 0.2525 },
  { name: "GPT-5.5 (effort xhigh)", total: 249.93, session: 0.9467 },
];

const groupNames = {
  local: "Locally served (vLLM)",
  external: "External API, open-weight",
  reference: "Proprietary API reference",
};

const state = {
  traffic: "high",
  metric: "f1",
  group: "all",
  resource: "tokens",
};

function distinctValues(rows, selector, descending = true) {
  const values = [...new Set(rows.map(selector))];
  return values.sort((left, right) => (descending ? right - left : left - right));
}

function detectionRankClass(row, metric) {
  const peers = detectionResults.filter((item) => item.group === row.group);
  const ranks = distinctValues(peers, (item) => item[state.traffic][metric]);
  const value = row[state.traffic][metric];
  if (value === ranks[0]) return "best";
  if (value === ranks[1]) return "second";
  return "";
}

function resourceRankClass(row, field) {
  const ranks = distinctValues(resourceResults, (item) => item[field], false);
  if (row[field] === ranks[0]) return "best";
  if (row[field] === ranks[1]) return "second";
  return "";
}

function costRankClass(row, field) {
  const ranks = distinctValues(costResults, (item) => item[field], false);
  if (row[field] === ranks[0]) return "best";
  if (row[field] === ranks[1]) return "second";
  return "";
}

function metric(value) {
  return value.toFixed(1);
}

function resourceServingGroup(name) {
  if (name.startsWith("GPT-5.5")) return "Proprietary API reference";
  if (
    ["Mistral", "DeepSeek", "MiMo", "MiniMax", "GLM"].some((prefix) =>
      name.startsWith(prefix),
    )
  ) {
    return "External open-weight";
  }
  return "Local open-weight";
}

function renderDetection() {
  const selected = detectionResults.filter(
    (row) => state.group === "all" || row.group === state.group,
  );
  const ranked = [...selected].sort(
    (left, right) =>
      right[state.traffic][state.metric] - left[state.traffic][state.metric],
  );
  const metricName =
    state.metric === "f1" ? "binary detection F1" : "exact identification";
  const trafficName =
    state.traffic === "low"
      ? "low background traffic"
      : "generated high background traffic";

  document.querySelector("#comparison-summary").textContent =
    `${ranked.length} configurations ranked by ${metricName} with ${trafficName}.`;

  document.querySelector("#result-bars").innerHTML = ranked
    .map((row) => {
      const value = row[state.traffic][state.metric];
      return `
        <div class="bar-row" role="img" aria-label="${row.name}: ${metric(value)} percent">
          <span class="bar-label" title="${row.name}">${row.name}</span>
          <span class="bar-track"><span class="bar-fill ${row.group}" style="width: ${value}%"></span></span>
          <span class="bar-value">${metric(value)}%</span>
        </div>`;
    })
    .join("");

  const body = document.querySelector("#detection-body");
  const groups =
    state.group === "all" ? ["local", "external", "reference"] : [state.group];
  body.innerHTML = groups
    .map((group) => {
      const rows = selected
        .filter((row) => row.group === group)
        .map((row) => {
          const values = row[state.traffic];
          return `
            <tr>
              <td>${row.name}</td>
              <td>${modelSizes[row.name]}</td>
              <td>${values.counts.join(" / ")}</td>
              <td>${metric(values.p)}</td>
              <td>${metric(values.r)}</td>
              <td class="${detectionRankClass(row, "f1")}">${metric(values.f1)}</td>
              <td>${metric(values.a)}</td>
              <td class="${detectionRankClass(row, "e")}">${metric(values.e)}</td>
            </tr>`;
        })
        .join("");
      return `<tr class="group-row"><th colspan="8" scope="rowgroup">${groupNames[group]}</th></tr>${rows}`;
    })
    .join("");
}

function renderResources() {
  const rows = [...resourceResults].sort(
    (left, right) => left[state.resource] - right[state.resource],
  );
  document.querySelector("#resource-body").innerHTML = rows
    .map(
      (row) => `
        <tr>
          <td>${row.name}</td>
          <td>${resourceServingGroup(row.name)}</td>
          <td class="${resourceRankClass(row, "modelCalls")}">${row.modelCalls.toLocaleString("en-US")}</td>
          <td class="${resourceRankClass(row, "toolCalls")}">${row.toolCalls.toLocaleString("en-US")}</td>
          <td class="${resourceRankClass(row, "tokens")}">${metric(row.tokens)}M</td>
          <td class="${resourceRankClass(row, "generated")}">${metric(row.generated)}M</td>
          <td class="${resourceRankClass(row, "cache")}">${metric(row.cache)}M</td>
          <td class="${resourceRankClass(row, "other")}">${metric(row.other)}M</td>
        </tr>`,
    )
    .join("");
}

function renderCosts() {
  document.querySelector("#cost-body").innerHTML = costResults
    .map(
      (row) => `
        <tr>
          <td>${row.name}</td>
          <td class="${costRankClass(row, "total")}">$${row.total.toFixed(2)}</td>
          <td class="${costRankClass(row, "session")}">$${row.session.toFixed(4)}</td>
        </tr>`,
    )
    .join("");
}

function activateButtons(container, attribute, value) {
  for (const button of container.querySelectorAll("button")) {
    button.setAttribute(
      "aria-pressed",
      String(button.dataset[attribute] === value),
    );
  }
}

document.querySelector("#traffic-controls").addEventListener("click", (event) => {
  const traffic = event.target.dataset.traffic;
  if (!traffic) return;
  state.traffic = traffic;
  activateButtons(event.currentTarget, "traffic", traffic);
  renderDetection();
});

document.querySelector("#metric-controls").addEventListener("click", (event) => {
  const selectedMetric = event.target.dataset.metric;
  if (!selectedMetric) return;
  state.metric = selectedMetric;
  activateButtons(event.currentTarget, "metric", selectedMetric);
  renderDetection();
});

document.querySelector("#group-filter").addEventListener("change", (event) => {
  state.group = event.target.value;
  renderDetection();
});

document.querySelector("#resource-controls").addEventListener("click", (event) => {
  const resource = event.target.dataset.resource;
  if (!resource) return;
  state.resource = resource;
  activateButtons(event.currentTarget, "resource", resource);
  renderResources();
});

const dialog = document.querySelector("#figure-dialog");
const dialogImage = document.querySelector("#figure-dialog-image");
const dialogTitle = document.querySelector("#figure-dialog-title");
const figureViewport = document.querySelector("#figure-viewport");
const figureOriginal = document.querySelector("#figure-original");
const zoomOutButton = document.querySelector("#figure-zoom-out");
const zoomInButton = document.querySelector("#figure-zoom-in");
const zoomResetButton = document.querySelector("#figure-zoom-reset");
const zoomLevel = document.querySelector("#figure-zoom-level");

const minFigureZoom = 1;
const maxFigureZoom = 4;
const figureZoomStep = 0.5;
let figureZoom = minFigureZoom;
let figureDrag = null;

function updateFigureZoomState() {
  zoomLevel.textContent = `${Math.round(figureZoom * 100)}%`;
  zoomOutButton.disabled = figureZoom <= minFigureZoom;
  zoomInButton.disabled = figureZoom >= maxFigureZoom;
  figureViewport.classList.toggle("is-zoomed", figureZoom > minFigureZoom);
}

function resetFigureZoom() {
  figureZoom = minFigureZoom;
  figureDrag = null;
  dialogImage.style.width = "100%";
  figureViewport.scrollLeft = 0;
  figureViewport.scrollTop = 0;
  figureViewport.classList.remove("is-dragging");
  updateFigureZoomState();
}

function setFigureZoom(nextZoom) {
  const boundedZoom = Math.min(
    maxFigureZoom,
    Math.max(minFigureZoom, nextZoom),
  );
  if (boundedZoom === figureZoom) return;

  const horizontalPosition =
    (figureViewport.scrollLeft + figureViewport.clientWidth / 2) /
    Math.max(figureViewport.scrollWidth, 1);
  const verticalPosition =
    (figureViewport.scrollTop + figureViewport.clientHeight / 2) /
    Math.max(figureViewport.scrollHeight, 1);

  figureZoom = boundedZoom;
  dialogImage.style.width = `${figureZoom * 100}%`;
  updateFigureZoomState();

  requestAnimationFrame(() => {
    figureViewport.scrollLeft =
      horizontalPosition * figureViewport.scrollWidth -
      figureViewport.clientWidth / 2;
    figureViewport.scrollTop =
      verticalPosition * figureViewport.scrollHeight -
      figureViewport.clientHeight / 2;
  });
}

for (const button of document.querySelectorAll("[data-figure]")) {
  button.addEventListener("click", () => {
    if (typeof dialog.showModal !== "function") {
      window.open(button.dataset.figure, "_blank", "noopener");
      return;
    }
    dialogImage.src = button.dataset.figure;
    dialogImage.alt = button.querySelector("img").alt;
    dialogTitle.textContent = button.dataset.title;
    figureOriginal.href = button.dataset.figure;
    resetFigureZoom();
    dialog.showModal();
    requestAnimationFrame(() => figureViewport.focus({ preventScroll: true }));
  });
}

zoomOutButton.addEventListener("click", () => {
  setFigureZoom(figureZoom - figureZoomStep);
});

zoomInButton.addEventListener("click", () => {
  setFigureZoom(figureZoom + figureZoomStep);
});

zoomResetButton.addEventListener("click", resetFigureZoom);

figureViewport.addEventListener(
  "wheel",
  (event) => {
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    setFigureZoom(figureZoom + (event.deltaY < 0 ? 0.25 : -0.25));
  },
  { passive: false },
);

figureViewport.addEventListener("dblclick", () => {
  if (figureZoom > minFigureZoom) {
    resetFigureZoom();
    return;
  }
  setFigureZoom(2);
});

figureViewport.addEventListener("keydown", (event) => {
  if (["+", "="].includes(event.key)) {
    event.preventDefault();
    setFigureZoom(figureZoom + figureZoomStep);
  } else if (["-", "_"].includes(event.key)) {
    event.preventDefault();
    setFigureZoom(figureZoom - figureZoomStep);
  } else if (event.key === "0") {
    event.preventDefault();
    resetFigureZoom();
  } else if (event.key === "ArrowLeft") {
    event.preventDefault();
    figureViewport.scrollBy({ left: -80 });
  } else if (event.key === "ArrowRight") {
    event.preventDefault();
    figureViewport.scrollBy({ left: 80 });
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    figureViewport.scrollBy({ top: -80 });
  } else if (event.key === "ArrowDown") {
    event.preventDefault();
    figureViewport.scrollBy({ top: 80 });
  }
});

figureViewport.addEventListener("pointerdown", (event) => {
  if (event.pointerType === "touch" || event.button !== 0 || figureZoom <= 1) {
    return;
  }
  figureDrag = {
    pointerId: event.pointerId,
    x: event.clientX,
    y: event.clientY,
    scrollLeft: figureViewport.scrollLeft,
    scrollTop: figureViewport.scrollTop,
  };
  figureViewport.setPointerCapture(event.pointerId);
  figureViewport.classList.add("is-dragging");
  event.preventDefault();
});

figureViewport.addEventListener("pointermove", (event) => {
  if (!figureDrag || event.pointerId !== figureDrag.pointerId) return;
  figureViewport.scrollLeft =
    figureDrag.scrollLeft - (event.clientX - figureDrag.x);
  figureViewport.scrollTop =
    figureDrag.scrollTop - (event.clientY - figureDrag.y);
});

function stopFigureDrag(event) {
  if (!figureDrag || event.pointerId !== figureDrag.pointerId) return;
  figureViewport.classList.remove("is-dragging");
  figureDrag = null;
}

figureViewport.addEventListener("pointerup", stopFigureDrag);
figureViewport.addEventListener("pointercancel", stopFigureDrag);

dialog.querySelector(".dialog-close").addEventListener("click", () => {
  dialog.close();
});

dialog.addEventListener("click", (event) => {
  if (event.target === dialog) dialog.close();
});

dialog.addEventListener("close", resetFigureZoom);

updateFigureZoomState();

renderDetection();
renderResources();
renderCosts();
