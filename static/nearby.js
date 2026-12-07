(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  root.WaitWiseNearby = api;
  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", function () {
        api.install(document);
      });
    } else {
      api.install(document);
    }
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  var messages = {
    loading: "Looking up venues near you…",
    denied: "Location access was denied. Your location was not sent. Enter a city, neighborhood, or postal code instead.",
    unavailable: "Your location is unavailable. Your location was not sent. Enter a city, neighborhood, or postal code instead.",
    invalid: "Those coordinates cannot be used. Enter a city, neighborhood, or postal code instead.",
    retry: "Venue search did not finish. Try again, or search by city, neighborhood, or postal code.",
  };

  function waitWiseFragment(html) {
    return typeof html === "string" && html.indexOf("data-nearby-status=") !== -1;
  }

  function startLookup(env) {
    var status = env.onStatus || function () {};
    var results = env.onResults || function () {};
    status(messages.loading);
    var geo = env.geolocation;
    if (!geo || typeof geo.getCurrentPosition !== "function") {
      status(messages.unavailable);
      return Promise.resolve("unavailable");
    }
    return new Promise(function (resolve) {
      geo.getCurrentPosition(
        function (position) {
          var url = "/nearby";
          var fetchImpl = env.fetch;
          fetchImpl(url, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Accept: "text/html",
            },
            body: JSON.stringify({
              latitude: position.coords.latitude,
              longitude: position.coords.longitude,
            }),
          }).then(function (response) {
            return response.text().then(function (html) {
              var fragment = waitWiseFragment(html);
              if (fragment && response.status === 400) {
                status(messages.invalid);
                results(html);
                resolve("invalid");
                return;
              }
              if (fragment && (response.status === 200 || response.status === 503)) {
                status("");
                results(html);
                resolve(response.status === 503 ? "unavailable" : "granted");
                return;
              }
              status(messages.retry);
              results("");
              resolve("retry");
            });
          }).catch(function () {
            status(messages.retry);
            results("");
            resolve("retry");
          });
        },
        function (error) {
          if (error && error.code === 1) {
            status(messages.denied);
            resolve("denied");
            return;
          }
          status(messages.unavailable);
          resolve("unavailable");
        },
        { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 }
      );
    });
  }

  function install(doc, env) {
    var button = doc.getElementById("use-location");
    var status = doc.getElementById("nearby-status");
    var results = doc.getElementById("nearby-results");
    if (!button || !status || !results || button.dataset.ready === "true") {
      return;
    }
    button.dataset.ready = "true";
    button.addEventListener("click", function () {
      button.disabled = true;
      var lookupEnv = env || {
        geolocation: typeof navigator !== "undefined" ? navigator.geolocation : null,
        fetch: typeof fetch !== "undefined" ? fetch.bind(globalThis) : null,
      };
      return startLookup({
        geolocation: lookupEnv.geolocation,
        fetch: lookupEnv.fetch,
        onStatus: function (text) {
          status.textContent = text;
        },
        onResults: function (html) {
          results.innerHTML = html;
        },
      }).then(function () {
        button.disabled = false;
      });
    });
  }

  return { messages: messages, startLookup: startLookup, install: install };
});
