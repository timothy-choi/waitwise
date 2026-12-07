const assert = require("node:assert");
const nearby = require("../../static/nearby.js");

function element(id) {
  return {
    id: id,
    disabled: false,
    dataset: {},
    textContent: "",
    innerHTML: "",
    listeners: {},
    addEventListener(type, fn) {
      this.listeners[type] = fn;
    },
    click() {
      return this.listeners.click();
    },
  };
}

function documentWith() {
  const nodes = {
    "use-location": element("use-location"),
    "nearby-status": element("nearby-status"),
    "nearby-results": element("nearby-results"),
  };
  return {
    nodes: nodes,
    getElementById(id) {
      return nodes[id];
    },
  };
}

function position(latitude, longitude) {
  return { coords: { latitude: latitude, longitude: longitude } };
}

async function testInstallDoesNotRequestLocation() {
  const doc = documentWith();
  let positionCalls = 0;
  let fetchCalls = 0;
  nearby.install(doc, {
    geolocation: {
      getCurrentPosition() {
        positionCalls += 1;
      },
    },
    fetch() {
      fetchCalls += 1;
      return Promise.resolve({ status: 200, text: async () => "" });
    },
  });
  assert.equal(positionCalls, 0);
  assert.equal(fetchCalls, 0);
  assert.equal(doc.nodes["use-location"].disabled, false);
}

async function testGrantedPostsCoordinatesWithoutAQueryString() {
  const seen = [];
  const outcome = await nearby.startLookup({
    geolocation: {
      getCurrentPosition(success) {
        success(position(47.11, 15.22));
      },
    },
    fetch(url, options) {
      seen.push({ url: url, options: options });
      return Promise.resolve({
        status: 200,
        text: async () => '<section data-nearby-status="results"><p>Café am Platz</p></section>',
      });
    },
    onStatus(text) {
      seen.push({ status: text });
    },
    onResults(html) {
      seen.push({ html: html });
    },
  });
  assert.equal(outcome, "granted");
  assert.equal(seen[0].status, nearby.messages.loading);
  assert.equal(seen[1].url, "/nearby");
  assert.equal(seen[1].url.includes("?"), false);
  assert.equal(seen[1].options.method, "POST");
  assert.deepEqual(JSON.parse(seen[1].options.body), {
    latitude: 47.11,
    longitude: 15.22,
  });
  const html = seen.find((item) => Object.prototype.hasOwnProperty.call(item, "html")).html;
  assert.equal(html.includes("Café am Platz"), true);
  assert.equal(html.includes("data-nearby-status="), true);
}

async function testDeniedDoesNotSendCoordinates() {
  let fetched = false;
  let status = "";
  const outcome = await nearby.startLookup({
    geolocation: {
      getCurrentPosition(_success, failure) {
        failure({ code: 1 });
      },
    },
    fetch() {
      fetched = true;
      return Promise.resolve({ status: 200, text: async () => "" });
    },
    onStatus(text) {
      status = text;
    },
  });
  assert.equal(outcome, "denied");
  assert.equal(fetched, false);
  assert.equal(status, nearby.messages.denied);
}

async function testUnavailableDoesNotSendCoordinates() {
  let fetched = false;
  const statuses = [];
  function record(text) {
    statuses.push(text);
  }
  const missing = await nearby.startLookup({
    geolocation: null,
    fetch() {
      fetched = true;
    },
    onStatus: record,
  });
  const timedOut = await nearby.startLookup({
    geolocation: {
      getCurrentPosition(_success, failure) {
        failure({ code: 3 });
      },
    },
    fetch() {
      fetched = true;
    },
    onStatus: record,
  });
  assert.equal(missing, "unavailable");
  assert.equal(timedOut, "unavailable");
  assert.equal(fetched, false);
  assert.deepEqual(statuses.filter((text) => text !== nearby.messages.loading), [
    nearby.messages.unavailable,
    nearby.messages.unavailable,
  ]);
}

async function testInvalidResponseKeepsTypedSearchAvailable() {
  const doc = documentWith();
  nearby.install(doc, {
    geolocation: {
      getCurrentPosition(success) {
        success(position(95, 15.22));
      },
    },
    fetch(url) {
      assert.equal(url, "/nearby");
      return Promise.resolve({
        status: 400,
        text: async () =>
          '<section data-nearby-status="invalid"><p>Those coordinates cannot be used.</p></section>',
      });
    },
  });
  await doc.nodes["use-location"].click();
  assert.equal(doc.nodes["nearby-status"].textContent, nearby.messages.invalid);
  assert.equal(doc.nodes["use-location"].disabled, false);
  assert.equal(doc.nodes["nearby-results"].innerHTML.includes("47.11"), false);
}

async function testGatewayResponseIsNotInserted() {
  const doc = documentWith();
  doc.nodes["nearby-results"].innerHTML = "<p>Previous venues</p>";
  const gateway = "<html><h1>502 Bad Gateway</h1><p>nginx</p></html>";
  nearby.install(doc, {
    geolocation: {
      getCurrentPosition(success) {
        success(position(47.11, 15.22));
      },
    },
    fetch() {
      return Promise.resolve({
        status: 502,
        text: async () => gateway,
      });
    },
  });
  await doc.nodes["use-location"].click();
  assert.equal(doc.nodes["nearby-status"].textContent, nearby.messages.retry);
  assert.equal(doc.nodes["nearby-results"].innerHTML, "");
  assert.equal(doc.nodes["nearby-results"].innerHTML.includes("502"), false);
  assert.equal(doc.nodes["nearby-results"].innerHTML.includes("nginx"), false);
  assert.equal(doc.nodes["nearby-results"].innerHTML.includes(gateway), false);
  assert.equal(doc.nodes["use-location"].disabled, false);

  const timeoutPage = "<html><h1>504 Gateway Timeout</h1></html>";
  let inserted = timeoutPage;
  let status = "";
  const outcome = await nearby.startLookup({
    geolocation: {
      getCurrentPosition(success) {
        success(position(47.11, 15.22));
      },
    },
    fetch() {
      return Promise.resolve({
        status: 504,
        text: async () => timeoutPage,
      });
    },
    onStatus(text) {
      status = text;
    },
    onResults(html) {
      inserted = html;
    },
  });
  assert.equal(outcome, "retry");
  assert.equal(status, nearby.messages.retry);
  assert.equal(inserted, "");
  assert.equal(inserted.includes("504"), false);
}

async function testProviderUnavailableFragmentStaysVisible() {
  let html = "";
  const outcome = await nearby.startLookup({
    geolocation: {
      getCurrentPosition(success) {
        success(position(47.11, 15.22));
      },
    },
    fetch() {
      return Promise.resolve({
        status: 503,
        text: async () =>
          '<section data-nearby-status="unavailable"><p>Venue search is temporarily unavailable.</p></section>',
      });
    },
    onResults(next) {
      html = next;
    },
  });
  assert.equal(outcome, "unavailable");
  assert.equal(html.includes("temporarily unavailable"), true);
  assert.equal(html.includes("data-nearby-status="), true);
}

async function testNetworkFailureClearsStaleResults() {
  let html = "<p>Previous venues</p>";
  let status = "";
  const outcome = await nearby.startLookup({
    geolocation: {
      getCurrentPosition(success) {
        success(position(47.11, 15.22));
      },
    },
    fetch() {
      return Promise.reject(new Error("offline"));
    },
    onStatus(text) {
      status = text;
    },
    onResults(next) {
      html = next;
    },
  });
  assert.equal(outcome, "retry");
  assert.equal(status, nearby.messages.retry);
  assert.equal(html, "");
}

async function main() {
  await testInstallDoesNotRequestLocation();
  await testGrantedPostsCoordinatesWithoutAQueryString();
  await testDeniedDoesNotSendCoordinates();
  await testUnavailableDoesNotSendCoordinates();
  await testInvalidResponseKeepsTypedSearchAvailable();
  await testGatewayResponseIsNotInserted();
  await testProviderUnavailableFragmentStaysVisible();
  await testNetworkFailureClearsStaleResults();
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
