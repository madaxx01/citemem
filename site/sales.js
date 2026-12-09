(() => {
  const developerSections = ["#playground", "#how-it-works", "#guides", "#examples", "#api", "#rules"];
  if (developerSections.includes(location.hash)) {
    location.replace("developers.html" + location.hash);
    return;
  }

  const { MemorySim, salesCases, applySalesMessage } = window.CiteMemSite;
  const updated = new Set();
  let selected = 0;
  const el = id => document.getElementById(id);
  const calendar = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  const dateLabel = message => calendar.format(new Date(message.date));

  function node(tag, text, className) {
    const element = document.createElement(tag);
    element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  const accountButtons = salesCases.map((account, index) => {
    const button = node("button", "", "account");
    button.type = "button";
    const mark = node("span", account.initials, "initials");
    mark.setAttribute("aria-hidden", "true");
    const label = node("span", "");
    label.append(node("strong", account.name), node("small", account.task));
    button.append(mark, label);
    button.addEventListener("click", () => select(index));
    el("accounts").append(button);
    return button;
  });

  function select(index) {
    selected = index;
    el("history").open = false;
    el("notice").textContent = "";
    render();
  }

  function render() {
    const account = salesCases[selected];
    const applied = updated.has(account.id);
    const sim = new MemorySim();
    applySalesMessage(sim, account, 0);
    if (applied) applySalesMessage(sim, account, 1);
    const records = sim.currentRecords(account.id);
    const message = account.messages[1];

    accountButtons.forEach((button, index) => button.setAttribute("aria-pressed", String(index === selected)));
    el("account-name").textContent = account.name;
    el("question").textContent = account.question;
    el("facts").replaceChildren();
    for (const [key, label] of Object.entries(account.fields)) {
      const record = records.find(item => item.key === key);
      const field = node("div", "", "fact");
      const value = node("dd", record.text);
      if (record.revision > 1) value.append(node("small", "Updated", "change"));
      field.append(node("dt", label), value);
      el("facts").append(field);
    }

    el("history-title").textContent = applied ? account.evidenceLabel : "View original notes";
    el("sources").replaceChildren();
    for (const [index, source] of account.messages.slice(0, applied ? 2 : 1).entries()) {
      const entry = node("article", "", "source");
      entry.append(node("strong", source.title), node("small", source.from + " · " + dateLabel(source)),
        node("p", source.body));
      if (index === 1) {
        for (const key of Object.keys(source.facts)) {
          const [previous, current] = sim.history(account.id, account.name, key);
          entry.append(node("p", account.fields[key] + " changed from “" + previous.text + "” to “" + current.text + "”.", "revision"));
        }
      }
      el("sources").append(entry);
    }

    el("mail-kind").textContent = applied ? "Added to briefing" : "Incoming message";
    el("mail-title").textContent = message.title;
    el("mail-sender").textContent = "From " + message.from;
    el("mail-date").dateTime = message.date;
    el("mail-date").textContent = dateLabel(message);
    el("mail-body").textContent = message.body;
    el("apply").textContent = applied ? "Next account →" : account.action;
    el("replay").hidden = !applied;
  }

  el("apply").addEventListener("click", () => {
    const account = salesCases[selected];
    if (updated.has(account.id)) {
      select((selected + 1) % salesCases.length);
      accountButtons[selected].focus();
    } else {
      updated.add(account.id);
      render();
      el("notice").textContent = account.name + " briefing updated.";
      el("history-title").focus();
    }
  });

  el("replay").addEventListener("click", () => {
    updated.delete(salesCases[selected].id);
    select(selected);
    el("apply").focus();
    el("notice").textContent = "Original briefing restored.";
  });
  select(0);
})();
