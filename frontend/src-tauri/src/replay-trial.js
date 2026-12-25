// Fixed actions only, against the disposable replay_trial.py installation.
async function replayTrial(action, visible) {
  const report = (state) =>
    window.__TAURI_INTERNALS__.invoke("mounted", { snapshot: { state } })
  const sleep = (ms) => new Promise((done) => setTimeout(done, ms))
  const paint = () =>
    visible
      ? new Promise((done) =>
          requestAnimationFrame(() => requestAnimationFrame(() => done())),
        )
      : sleep(0)
  const find = (selector) => document.querySelector(".snapshots " + selector)
  const button = (label) =>
    Array.from(document.querySelectorAll(".transport button")).find(
      (b) => b.textContent === label,
    )
  const set = (node, value) => {
    const input = node instanceof HTMLInputElement
    Object.getOwnPropertyDescriptor(
      Object.getPrototypeOf(node),
      "value",
    ).set.call(node, value)
    node.dispatchEvent(new Event(input ? "input" : "change", { bubbles: true }))
  }
  const wait = async (test) => {
    for (let i = 0; i < 250; i++) {
      if (test()) return
      await sleep(25)
    }
    throw Error("timeout")
  }
  const stamp = (sec) =>
    new Date(Date.UTC(2024, 0, 7, 22, 0, sec))
      .toISOString()
      .slice(0, 19)
      .replace("T", " ")
  const data = {
    ms: [],
    draw: [],
    late: 0,
    missed: 0,
    over: 0,
    width: innerWidth,
    height: innerHeight,
    dpr: devicePixelRatio,
  }
  let stage = action
  async function measure(label, index = 0, due = 0) {
    const charts = find(".charts")
    const before = charts.dataset.request
    const change = index % 10 === 6
    const side = ["ask", "spread", "bid"][Math.floor(index / 10) % 3]
    let observer, timeout
    const loaded = new Promise((resolve, reject) => {
      observer = new MutationObserver(() => {
        if (charts.dataset.request && charts.dataset.request !== before)
          resolve()
      })
      observer.observe(charts, {
        attributes: true,
        attributeFilter: ["data-request"],
      })
      timeout = setTimeout(reject, 10000)
    })
    const t = performance.now()
    if (change) set(find(".snapshot-form label:last-of-type select"), side)
    try {
      button(label).click()
      await loaded
    } finally {
      clearTimeout(timeout)
      observer.disconnect()
    }
    const mounted = performance.now()
    await paint()
    const end = performance.now()
    if (charts.querySelectorAll(".chart:has(.quote):has(canvas)").length !== 6)
      throw Error("partial")
    if (change) {
      if (
        charts.querySelectorAll('.chart[aria-label$=" ' + side + '"]')
          .length !== 6
      )
        data.missed++
      if (end - due > 100) data.late++
    }
    if (end - t > 100) data.over++
    data.ms.push(end - t)
    data.draw.push(end - mounted)
  }
  async function seek(position, full) {
    const [from, to] = document.querySelectorAll(".snapshot-form input")
    set(from, stamp(full ? 151800 : position - 1800))
    set(to, stamp(full ? 180600 : position + 1800))
    const [time, seq] = document.querySelectorAll(".transport input")
    set(time, stamp(position))
    set(seq, "18446744073709551615")
    await wait(
      () =>
        button("Seek") &&
        !button("Seek").disabled &&
        seq.value === "18446744073709551615" &&
        time.value === stamp(position),
    )
    await measure("Seek")
  }
  try {
    if (action === "trial-open") {
      document.querySelectorAll("nav button")[1].click()
      await wait(() => find(".dataset-picker select")?.options.length === 2)
      const [pair, version] = document.querySelectorAll(
        ".dataset-picker select",
      )
      set(pair, "EURUSD")
      await wait(() => version.options.length === 2)
      set(version, version.options[1].value)
      await wait(() => find(".snapshot-form input"))
      window.trialKey = version.value
      stage = "cold"
      await seek(179939, true)
      if (!find(".holes")) throw Error("no known hole")
    } else if (action === "trial-seek") {
      for (let i = 0; i < (visible ? 10 : 1); i++) {
        for (const at of [3600, 90000, 180000]) {
          stage = "prefix " + at
          await seek(at, false)
        }
      }
    } else {
      const warm = action === "trial-warm"
      if (warm) await seek(179939, true)
      const start = performance.now()
      for (let i = 0; i < (warm ? 10 : visible ? 100 : 7); i++) {
        const due = start + i * 100
        if (visible) await sleep(Math.max(0, due - performance.now()))
        stage = "step " + i
        await measure("Step", warm ? 0 : i, due)
        const [time, seq] = document.querySelectorAll(".transport input")
        const position = i + (warm ? 0 : 10)
        if (
          time.value !== stamp(179940 + 2 * Math.floor(position / 2)) ||
          Number(seq.value) !== 179640 + position
        )
          throw Error("sequence")
      }
      data.wall = performance.now() - start
    }
    if (
      window.trialKey !==
      find(".dataset-picker label:nth-child(2) select").value
    )
      throw Error("version")
    return report(data)
  } catch {
    return report({ failed: stage })
  }
}
