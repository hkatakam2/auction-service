import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";

const accepted201 = new Counter("accepted_201");
const rejected400 = new Counter("rejected_400");
const busy503 = new Counter("busy_503");
const unexpectedErrors = new Counter("unexpected_errors");

export const options = {
  scenarios: {
    bid_spike: {
      executor: "per-vu-iterations",
      vus: 50,
      iterations: 1,
      maxDuration: "30s",
    },
  },
};

export function setup() {
  const closeTime = new Date(Date.now() + 20 * 1000).toISOString();
  const payload = JSON.stringify({
    title: "k6 Spike Test Lot - 2023 Porsche 911",
    starting_price: 10000,
    close_time: closeTime,
  });

  const res = http.post(`${BASE_URL}/lots`, payload, {
    headers: { "Content-Type": "application/json" },
  });

  if (res.status !== 201) {
    throw new Error(`Failed to create lot in setup: ${res.status} ${res.body}`);
  }

  const lot = res.json();
  return { lotId: lot.id };
}

export default function (data) {
  const bidderId = `dealer-${__VU}`;
  const amount = 10000 + __VU * 100;

  const res = http.post(
    `${BASE_URL}/lots/${data.lotId}/bids`,
    JSON.stringify({ bidder_id: bidderId, amount }),
    {
      headers: { "Content-Type": "application/json" },
    }
  );

  if (res.status === 201) {
    accepted201.add(1);
  } else if (res.status === 400) {
    rejected400.add(1);
  } else if (res.status === 503) {
    busy503.add(1);
  } else {
    unexpectedErrors.add(1);
  }

  check(res, {
    "status is 201, 400, or 503 (never 500)": (r) =>
      r.status === 201 || r.status === 400 || r.status === 503,
  });
}

export function teardown(data) {
  const res = http.get(`${BASE_URL}/lots/${data.lotId}`);
  if (res.status === 200) {
    const lot = res.json();
    console.log(
      `TEARDOWN lot_id=${lot.id} current_price=${lot.current_price} highest_bidder_id=${lot.highest_bidder_id} extension_count=${lot.extension_count}`
    );
  } else {
    console.log(`TEARDOWN failed to fetch lot ${data.lotId}: ${res.status}`);
  }
}
