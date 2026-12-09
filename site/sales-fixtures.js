/* Fictional accounts and deterministic extraction fixtures for the sales walkthrough. */
(() => {
  const salesCases = [
    {
      id: "proposal", name: "Acme Studio", task: "Route a proposal", initials: "AS",
      question: "Who gets the proposal, and what did we promise?",
      action: "Update proposal brief", evidenceLabel: "Why this contact?",
      fields: { recipient: "Proposal recipient", terms: "Proposal details", technical: "Technical contact" },
      messages: [
        { title: "Discovery call", from: "Sales rep’s notes", date: "2027-02-01",
          body: "Proposal recipient: Jordan Lee. Our commitment: pricing for 25 seats by Friday. Technical contact: Jordan Lee.",
          facts: { recipient: "Jordan Lee", terms: "pricing for 25 seats by Friday", technical: "Jordan Lee" } },
        { title: "Purchasing contact", from: "Jordan Lee", date: "2027-02-02",
          body: "Priya Shah is handling purchasing now. Please send her the proposal. I’ll still be your technical contact. Thanks, Jordan Lee.",
          facts: { recipient: "Priya Shah" } },
      ],
    },
    {
      id: "quote", name: "Juniper Goods", task: "Revise a quote", initials: "JG",
      question: "What should I put in the revised quote?",
      action: "Revise quote brief", evidenceLabel: "Why this seat count?",
      fields: { quantity: "Seat count", billing: "Billing terms", approver: "Quote approver" },
      messages: [
        { title: "Pilot scoping call", from: "Sales rep’s notes", date: "2027-02-08",
          body: "Quote 12 seats for the pilot on an annual plan. Send the quote to Elena Park for approval.",
          facts: { quantity: "12 seats", billing: "annual plan", approver: "Elena Park" } },
        { title: "Adding the support team", from: "Elena Park", date: "2027-02-10",
          body: "Support is joining the rollout. Could you revise the quote to cover 30 seats? Finance is happy with the annual plan.",
          facts: { quantity: "30 seats" } },
      ],
    },
    {
      id: "renewal", name: "Harbor Supply", task: "Hand off a renewal", initials: "HS",
      question: "What does the new account owner need to know?",
      action: "Prepare updated handoff", evidenceLabel: "Why this handoff?",
      fields: { owner: "Account owner", renewal: "Renewal deadline", next: "Next action" },
      messages: [
        { title: "Renewal planning notes", from: "Account team", date: "2027-03-04",
          body: "Maya Chen owns this account. The contract renews on March 31. Next action: book a renewal call.",
          facts: { owner: "Maya Chen", renewal: "March 31", next: "book a renewal call" } },
        { title: "Renewal handoff", from: "Maya Chen", date: "2027-03-05",
          body: "Alex Reed is taking over Harbor. The renewal call is booked for Tuesday. Alex, please send the usage report before Tuesday’s call.",
          facts: { owner: "Alex Reed", next: "send the usage report before Tuesday’s call" } },
      ],
    },
  ];

  function applySalesMessage(sim, account, index) {
    const message = account.messages[index];
    const sourceId = account.id + "-" + index;
    sim.ingest(account.id, {
      source_id: sourceId, text: message.body, subject: account.name,
      origin: "user", observed_at: Date.parse(message.date) / 1000,
    });
    const changes = Object.entries(message.facts).map(([key, quote]) => ({
      subject: account.name, key, text: quote, kind: "fact", status: "asserted",
      expected_revision: sim.history(account.id, account.name, key).length,
      evidence: [{ source_id: sourceId, quote }],
    }));
    sim.applyExtraction(account.id, { processed_ids: [sourceId], changes });
  }

  Object.assign(window.CiteMemSite, { salesCases, applySalesMessage });
})();
