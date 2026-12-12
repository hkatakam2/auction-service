import http from "k6/http";
import { check, sleep } from "k6";
import { Counter } from "k6/metrics";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";

const cacheHits = new Counter("cache_hits");
const cacheMisses = new Counter("cache_misses");
const cacheBypass = new Counter("cache_bypass");
const liveReads = new Counter("live_reads");
const bidsPlaced = new Counter("bids_placed");

export const options = {
  scenarios: {
    viewers: {
      executor: "constant-vus",
      vus: 25,
      duration: "15s",
      exec: "viewAuction",
    },
    bidders: {
      executor: "constant-vus",
      vus: 2,
      duration: "15s",
      exec: "placeBid",
    },
  },
};

export function setup() {
  const closeTime = new Date(Date.now() + 5 * 60 * 1000).toISOString();
  const lotRes = http.post(
    `${BASE_URL}/lots`,
    JSON.stringify({
      title: "k6 Read/Write Mix Lot - 2023 Porsche 911",
      starting_price: 10000,
      close_time: closeTime,
    }),
    { headers: { "Content-Type": "application/json" } }
  );

  if (lotRes.status !== 201) {
    throw new Error(`Failed to create lot: ${lotRes.status} ${lotRes.body}`);
  }

  const lot = lotRes.json();
  for (let i = 1; i <= 25; i++) {
    const bidRes = http.post(
      `${BASE_URL}/lots/${lot.id}/bids`,
      JSON.stringify({ bidder_id: `seed-dealer-${i}`, amount: 10000 + i * 100 }),
      { headers: { "Content-Type": "application/json" } }
    );
    if (bidRes.status !== 201) {
      throw new Error(`Failed to seed bid ${i}: ${bidRes.status} ${bidRes.body}`);
    }
  }

  return { lotId: lot.id };
}

export function viewAuction(data) {
  const lotRes = http.get(`${BASE_URL}/lots/${data.lotId}`);
  liveReads.add(1);
  check(lotRes, { "live lot 200": (r) => r.status === 200 });

  const page = __ITER % 5 === 0 ? 2 : 1;
  const histRes = http.get(
    `${BASE_URL}/lots/${data.lotId}/bids?page=${page}&page_size=10`
  );
  check(histRes, { "history 200": (r) => r.status === 200 });

  const xCache = histRes.headers["X-Cache"];
  if (xCache === "HIT") {
    cacheHits.add(1);
  } else if (xCache === "MISS") {
    cacheMisses.add(1);
  } else if (xCache === "BYPASS") {
    cacheBypass.add(1);
  }

  sleep(0.05);
}

export function placeBid(data) {
  const amount = 20000 + __ITER * 1000 + __VU * 100;
  const res = http.post(
    `${BASE_URL}/lots/${data.lotId}/bids`,
    JSON.stringify({ bidder_id: `live-dealer-${__VU}`, amount }),
    { headers: { "Content-Type": "application/json" } }
  );
  if (res.status === 201) {
    bidsPlaced.add(1);
  }
  check(res, {
    "bid status 201/400/503": (r) =>
      r.status === 201 || r.status === 400 || r.status === 503,
  });
  sleep(1);
}
