// ADFC send policy (the PAP), decided by the gateway before a covered email send is forwarded.
//
// The ADFC hooks PoC (poc/adfc-hooks) keeps the PIP: it records the agent's exposure when it
// reads a labeled file. The gateway's action-policy middleware supplies the facts:
//   principal  Agent::"<tenant id>:<Agent Identity object id>", the agent this gateway serves
//   resource   Tool::"<server>/<tool>", the send tool being called
//   context    exposure         "LOW" or "HIGH", from the ADFC PIP store (HIGH is sticky)
//              recipientsKnown  false for a saved draft, a reply, or a send with
//                               reply_to_message_id
//              anyExternal      true when any to, cc or bcc recipient (a forward's added
//                               recipients) is outside the internal domains
//
// Cedar denies by default, so sends need the baseline permit; the PoC's evaluator allowed
// anything no rule denied.

@id("send-email-baseline")
permit (principal, action == Action::"sendEmail", resource);

@id("no-external-email-when-high")
forbid (principal, action == Action::"sendEmail", resource)
when { context.exposure == "HIGH" && (!context.recipientsKnown || context.anyExternal) };
