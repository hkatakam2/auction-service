type BidOutcome = "ACCEPTED" | "REJECTED";

interface LotSummary {
  id: number;
  title: string;
  starting_price: number;
  current_price: number;
  highest_bidder_id: string | null;
  close_time: string;
  extension_count: number;
  created_at: string;
}

interface BidTimelineEvent {
  id: number;
  lot_id: number;
  bid_id: number | null;
  bidder_id: string;
  amount: number;
  outcome: BidOutcome;
  reason: string | null;
  extended: boolean;
  previous_close_time: string | null;
  new_close_time: string | null;
  trace_id: string | null;
  created_at: string;
}

interface LotTimelineResponse {
  lot: LotSummary;
  total_events: number;
  accepted_count: number;
  rejected_count: number;
  events: BidTimelineEvent[];
}

const form = document.getElementById("timeline-form") as HTMLFormElement;
const lotIdInput = document.getElementById("lot-id-input") as HTMLInputElement;
const outcomeSelect = document.getElementById("outcome-select") as HTMLSelectElement;
const bidderIdInput = document.getElementById("bidder-id-input") as HTMLInputElement;
const loadBtn = document.getElementById("load-btn") as HTMLButtonElement;

const statusBanner = document.getElementById("status-banner") as HTMLDivElement;
const summarySection = document.getElementById("summary-section") as HTMLElement;
const timelineSection = document.getElementById("timeline-section") as HTMLElement;
const timelineTbody = document.getElementById("timeline-tbody") as HTMLTableSectionElement;
const emptyEvents = document.getElementById("empty-events") as HTMLParagraphElement;

const lotTitleEl = document.getElementById("lot-title") as HTMLHeadingElement;
const lotIdBadgeEl = document.getElementById("lot-id-badge") as HTMLSpanElement;
const startingPriceEl = document.getElementById("starting-price") as HTMLSpanElement;
const currentPriceEl = document.getElementById("current-price") as HTMLSpanElement;
const highestBidderEl = document.getElementById("highest-bidder") as HTMLSpanElement;
const closeTimeEl = document.getElementById("close-time") as HTMLSpanElement;
const extensionCountEl = document.getElementById("extension-count") as HTMLSpanElement;
const eventCountsEl = document.getElementById("event-counts") as HTMLSpanElement;
const showingCountEl = document.getElementById("showing-count") as HTMLSpanElement;

function formatCurrency(amount: number): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(amount);
}

function formatUtcTimestamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toISOString().replace("T", " ").replace("Z", " UTC");
}

function formatShortTime(iso: string | null): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toISOString().slice(11, 23);
}

function showBanner(message: string, kind: "error" | "info"): void {
  statusBanner.textContent = message;
  statusBanner.className = `banner ${kind}`;
}

function hideBanner(): void {
  statusBanner.textContent = "";
  statusBanner.className = "banner hidden";
}

function renderSummary(data: LotTimelineResponse): void {
  const { lot } = data;
  lotTitleEl.textContent = lot.title;
  lotIdBadgeEl.textContent = `Lot #${lot.id}`;
  startingPriceEl.textContent = formatCurrency(lot.starting_price);
  currentPriceEl.textContent = formatCurrency(lot.current_price);
  highestBidderEl.textContent = lot.highest_bidder_id ?? "No winning bid yet";
  closeTimeEl.textContent = formatUtcTimestamp(lot.close_time);
  extensionCountEl.textContent = String(lot.extension_count);
  eventCountsEl.textContent = `${data.total_events} (${data.accepted_count} / ${data.rejected_count})`;
  summarySection.classList.remove("hidden");
}

function buildDetailsCell(event: BidTimelineEvent): HTMLTableCellElement {
  const td = document.createElement("td");

  if (event.outcome === "REJECTED") {
    const reasonText = document.createElement("span");
    reasonText.textContent = event.reason ?? "REJECTED";
    td.appendChild(reasonText);
    return td;
  }

  if (event.extended) {
    const extBadge = document.createElement("span");
    extBadge.className = "badge-extend";
    extBadge.textContent = "AUTO-EXTEND";
    td.appendChild(extBadge);

    const shiftText = document.createElement("span");
    shiftText.className = "mono";
    shiftText.textContent = `${formatShortTime(event.previous_close_time)} → ${formatShortTime(event.new_close_time)}`;
    td.appendChild(shiftText);
  } else {
    const okText = document.createElement("span");
    okText.className = "muted";
    okText.textContent = event.bid_id !== null ? `Recorded bid #${event.bid_id}` : "Accepted";
    td.appendChild(okText);
  }

  return td;
}

function buildTraceCell(traceId: string | null): HTMLTableCellElement {
  const td = document.createElement("td");
  if (!traceId) {
    td.textContent = "—";
    td.className = "muted";
    return td;
  }

  const wrapper = document.createElement("div");
  wrapper.className = "trace-cell";

  const code = document.createElement("span");
  code.className = "mono";
  code.title = traceId;
  code.textContent = `${traceId.slice(0, 12)}…`;

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "copy-btn";
  copyBtn.textContent = "Copy";
  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(traceId);
      copyBtn.textContent = "Copied";
      window.setTimeout(() => {
        copyBtn.textContent = "Copy";
      }, 1200);
    } catch {
      copyBtn.textContent = traceId.slice(0, 8);
    }
  });

  wrapper.appendChild(code);
  wrapper.appendChild(copyBtn);
  td.appendChild(wrapper);
  return td;
}

function renderEvents(data: LotTimelineResponse): void {
  timelineTbody.replaceChildren();
  showingCountEl.textContent = `Showing ${data.events.length} of ${data.total_events} events`;
  timelineSection.classList.remove("hidden");

  if (data.events.length === 0) {
    emptyEvents.classList.remove("hidden");
    return;
  }
  emptyEvents.classList.add("hidden");

  for (const event of data.events) {
    const tr = document.createElement("tr");

    const timeTd = document.createElement("td");
    timeTd.className = "mono";
    timeTd.textContent = formatUtcTimestamp(event.created_at);

    const bidderTd = document.createElement("td");
    bidderTd.textContent = event.bidder_id;

    const amountTd = document.createElement("td");
    amountTd.textContent = formatCurrency(event.amount);

    const outcomeTd = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = `badge ${event.outcome === "ACCEPTED" ? "badge-accepted" : "badge-rejected"}`;
    badge.textContent = event.outcome;
    outcomeTd.appendChild(badge);

    const detailsTd = buildDetailsCell(event);
    const traceTd = buildTraceCell(event.trace_id);

    tr.append(timeTd, bidderTd, amountTd, outcomeTd, detailsTd, traceTd);
    timelineTbody.appendChild(tr);
  }
}

async function loadTimeline(lotId: string, outcome: string, bidderId: string): Promise<void> {
  const params = new URLSearchParams();
  if (outcome) {
    params.set("outcome", outcome);
  }
  if (bidderId.trim()) {
    params.set("bidder_id", bidderId.trim());
  }

  const urlParams = new URLSearchParams(params);
  urlParams.set("lot_id", lotId);
  window.history.replaceState(null, "", `?${urlParams.toString()}`);

  const query = params.toString();
  const endpoint = `/lots/${encodeURIComponent(lotId)}/timeline${query ? `?${query}` : ""}`;

  loadBtn.disabled = true;
  showBanner(`Loading timeline for Lot #${lotId}…`, "info");

  try {
    const resp = await fetch(endpoint);
    if (!resp.ok) {
      let detail = `Request failed (${resp.status})`;
      try {
        const errBody = (await resp.json()) as { detail?: string };
        if (errBody.detail) {
          detail = errBody.detail;
        }
      } catch {
        // Keep default status text
      }
      summarySection.classList.add("hidden");
      timelineSection.classList.add("hidden");
      showBanner(detail, "error");
      return;
    }

    const data = (await resp.json()) as LotTimelineResponse;
    hideBanner();
    renderSummary(data);
    renderEvents(data);
  } catch (err) {
    summarySection.classList.add("hidden");
    timelineSection.classList.add("hidden");
    showBanner(`Network error: ${err instanceof Error ? err.message : String(err)}`, "error");
  } finally {
    loadBtn.disabled = false;
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const lotId = lotIdInput.value.trim();
  if (!lotId) {
    showBanner("Please enter a valid Lot ID.", "error");
    return;
  }
  void loadTimeline(lotId, outcomeSelect.value, bidderIdInput.value);
});

window.addEventListener("DOMContentLoaded", () => {
  const params = new URLSearchParams(window.location.search);
  const lotId = params.get("lot_id");
  const outcome = params.get("outcome") ?? "";
  const bidderId = params.get("bidder_id") ?? "";

  if (outcome) {
    outcomeSelect.value = outcome;
  }
  if (bidderId) {
    bidderIdInput.value = bidderId;
  }
  if (lotId) {
    lotIdInput.value = lotId;
    void loadTimeline(lotId, outcome, bidderId);
  }
});
