// Fixed hidden-window actions for the synthetic monthly fixture. Return only
// control state, counts and refusal checks through the existing mount probe.
async function marketSmoke(action, launch, ticket) {
  const invoke = window.__TAURI_INTERNALS__.invoke
  const report = (state) => invoke("mounted", { snapshot: { state } })
  const find = (selector) => document.querySelector(selector)
  const wait = async (ready) => {
    for (let i = 0; i < 90; ++i) {
      if (ready()) return
      await new Promise((resolve) => setTimeout(resolve, 80))
    }
    throw new Error("timeout")
  }
  const set = (node, value) => {
    const input = node instanceof HTMLInputElement
    Object.getOwnPropertyDescriptor(
      Object.getPrototypeOf(node),
      "value",
    ).set.call(node, value)
    node.dispatchEvent(new Event(input ? "input" : "change", { bubbles: true }))
  }
  let stage = "catalog"
  try {
    document.querySelectorAll("nav button")[1].click()
    await wait(() => find(".dataset-picker select")?.options.length === 2)
    const [pair, version] = document.querySelectorAll(".dataset-picker select")
    if (action === "chart-ties" || action === "chart-resume") {
      const [time, seq] = document.querySelectorAll(".transport input")
      const button = (label) =>
        Array.from(document.querySelectorAll(".transport button")).find(
          (b) => b.textContent === label,
        )
      if (action === "chart-ties") {
        stage = "tied positions"
        set(time, "2024-02-01 05:00:00")
        set(seq, "0")
        const previous = find(".snapshots .charts").dataset.request
        await wait(() => !button("Seek").disabled && seq.value === "0")
        stage = "initial seek"
        button("Seek").click()
        await wait(
          () =>
            find(".snapshots .charts").dataset.request &&
            find(".snapshots .charts").dataset.request !== previous &&
            seq.value === "0",
        )
        for (const id of ["1", "2"]) {
          stage = "step " + id
          const before = find(".snapshots .charts").dataset.request
          button("Step").click()
          await wait(
            () =>
              seq.value === id &&
              time.value === "2024-02-01 05:00:00" &&
              find(".snapshots .charts").dataset.request !== before &&
              document.querySelectorAll(".chart:has(.candles canvas)")
                .length === 6,
          )
        }
        stage = "play"
        button("Play").click()
        await wait(() => Number(seq.value) >= 3 && !!button("Pause"))
        stage = "leave"
        document.querySelectorAll("nav button")[4].click()
        await wait(() => !!button("Play"))
        window.pausedAt = [seq.value, time.value]
        return report("paused")
      }
      return report(
        button("Play") &&
          Number(seq.value) >= 3 &&
          window.pausedAt.every((v, i) => v === [seq.value, time.value][i])
          ? "restored"
          : "lost",
      )
    }
    if (action === "chart-prefix") {
      stage = "future isolation"
      const labels = new Set()
      for (let n = 1; n <= 3; n++) {
        set(version, version.options[n].value)
        // Read to the end first to expose any later extreme or additional gap.
        await wait(() => find(".snapshot-form"))
        const [from, to] = document.querySelectorAll(".snapshot-form input")
        set(from, "2024-02-01 05:00:00")
        set(to, "2024-02-01 06:00:00")
        await wait(() => find(".snapshot-form button:enabled"))
        find(".snapshot-form button").click()
        await wait(() => find(".charts").dataset.request && find(".holes"))
        const before = find(".charts").dataset.request
        set(find(".transport input"), "2024-02-01 05:31:00")
        Array.from(document.querySelectorAll(".transport button"))
          .find((b) => b.textContent === "Seek")
          .click()
        await wait(
          () =>
            find(".charts").dataset.request &&
            find(".charts").dataset.request !== before &&
            find(".holes"),
        )
        labels.add(find(".charts").textContent)
      }
      // Two immutable histories share the same scale and one uses an extra decimal.
      return report(labels.size === 2 ? "unchanged" : "changed")
    }
    if (action === "chart-deny") {
      // Exercise the same native boundary with a caller bypassing the form.
      const key = {
        instrument: pair.value,
        version: version.selectedOptions[0].text.split(" ")[0],
      }
      for (const minute of ["05", "10"]) {
        const start =
          BigInt(Date.parse("2024-02-05T05:" + minute + ":00Z")) * 1000n
        const range = {
          startUtcUs: String(start),
          endUtcUs: String(start + 1n),
        }
        const query = {
          key,
          range,
          policyRevision: "reviewed-synthetic-v1",
          cursor: { availableUtcUs: String(start), sourceSequence: "0" },
          timeframes: ["MINUTE_5"],
        }
        const request = {
          page: { requestId: crypto.randomUUID(), limit: 1 },
          query,
        }
        const read = (ticket) =>
          invoke("market_read", {
            launch,
            ticket,
            selection: { kind: "bars", request },
          }).then(
            () => "unexpected",
            (error) => error,
          )
        if ((await read()) !== "failed" || (await read(ticket)) !== "refused")
          return report("denial failed")
        ticket.order++
      }
      return report("denied")
    }
    if (action !== "chart-check") {
      stage = "selection"
      set(pair, "EURUSD")
      await wait(() => version.options.length === 4)
      set(version, version.options[action === "chart-other" ? 2 : 1].value)
      await wait(() => find(".snapshot-form"))
      const [from, to] = document.querySelectorAll(".snapshot-form input")
      const denied = action === "chart-refuse"
      set(from, denied ? "2024-02-05 05:00:00" : "2024-02-01 05:00:00")
      set(to, denied ? "2024-02-05 05:01:00" : "2024-02-01 06:00:00")
      set(find(".snapshot-form select"), action === "chart-one" ? "5m" : "all")
      stage = "request"
      await wait(() => find(".snapshot-form button:enabled"))
      find(".snapshot-form button").click()
      if (denied) {
        await wait(() => find(".charts")?.textContent.includes("Read refused"))
        return report(find(".charts :is(canvas,.quote)") ? "stale" : "clear")
      }
    }
    stage = "canvas"
    await wait(() => find(".candles canvas"))
    if (action === "chart-other") {
      find(".chart:last-child .zoom").click()
      await wait(
        () => find(".chart:last-child .zoom").textContent === "Fit all",
      )
    }
    return report({
      version: String(version.selectedIndex - 1),
      charts: document.querySelectorAll(
        ".chart:has(.candles canvas):has(.quote)",
      ).length,
      logos: document.querySelectorAll(".candles a").length,
      zoomed: find(".chart:last-child .zoom")?.textContent === "Fit all",
    })
  } catch {
    return report(stage)
  }
}
