// ADFC action policy, decided by the SPEAR gateway's action-policy middleware before each call
// is forwarded. Cedar decides; the gateway supplies facts and keeps no risk state of its own.
//
//   principal  Agent::"<tenant id>:<Agent Identity object id>", the agent this gateway serves
//   resource   Tool::"<server>/<tool>", the tool being called
//   actions    callTool        every call (the group); sendEmail and readFile are in it
//              sendEmail       covered email sends
//              readFile        covered file reads
//              reportSignal    asked after an allowed, forwarded read: report it as a risk
//                              signal? (the local sink then makes the agent HIGH, sticky until
//                              adfc_cli.py reset)
//   context    every call      server, tool, risk ("None"|"Low"|"Medium"|"High"),
//                              riskRank (0|10|50|100), riskState, riskAvailable; risk is read
//                              only for actions whose policies use it
//              sendEmail       recipientsKnown (false for a draft, a reply, or reply_to_message_id),
//                              anyExternal (any to/cc/bcc, or a forward's added recipient,
//                              outside the internal domains)
//              readFile,       label (GUID or ""), labelName, labelRisk ("LOW"|"HIGH", from
//              reportSignal    spear/label-map.json; no or unknown label is HIGH)
//
// Cedar denies by default, so every call needs a permit (calls-baseline), and forbids are
// exceptions to it. The gateway reloads this file while it runs when
// [middleware.action-policy] reload_policies is true.

@id("calls-baseline")
permit (principal, action in Action::"callTool", resource);

// Disabled example: refuse every HIGH-risk (Confidential or unlabeled) read before it is
// forwarded. A refused read is not reported, so with this on, reads never raise the agent's
// risk. Add `context.riskRank >= 50 &&` to the condition to refuse them only once the agent is
// already at risk.
//@id("no-confidential-reads-when-risky")
//forbid (principal, action == Action::"readFile", resource)
//when { context.labelRisk == "HIGH" };

// Cause: reading a HIGH-risk file is reported, which raises the agent's risk.
@id("report-confidential-reads")
permit (principal, action == Action::"reportSignal", resource)
when { context.labelRisk == "HIGH" };

@id("send-email-baseline")
permit (principal, action == Action::"sendEmail", resource);

// Consequence: while the agent's risk is Medium or High, no email to recipients outside the
// tenant, or whose recipients can't be checked first.
@id("no-external-email-when-high-risk")
forbid (principal, action == Action::"sendEmail", resource)
when { context.riskRank >= 50 && (!context.recipientsKnown || context.anyExternal) };
