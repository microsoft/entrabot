# Foundry Autopilot: prove which hired Agent User reaches Graph

> **State:** Under review
> Feature: [#200](https://github.com/microsoft/entrabot/issues/200) | Design Task: [#201](https://github.com/microsoft/entrabot/issues/201) | Owner: brandwe
> Approval: Pending

**Proposed 2026-12-18.** Decide whether to pursue a separate Foundry channel
and identity adapter, initially limited to a read-only identity check. Is a
directory-verified binding for one hire per host sufficient for a trial?

**Sequencing:** keep the [headless decision](https://github.com/microsoft/entrabot/issues/199#issuecomment-7852039023).
Wait until [#198](198-headless-cloud-runtime.md)'s first slice runs before
considering a second SDK, even for transport. Would a maintainer explicitly
allow an earlier channel-only experiment? Unless separately recorded, no.
This proposal neither changes the Copilot SDK model loop nor authorizes code
or tenant operations.

## Problem and scope

Release Engineering and Support want the same logic without sharing rights.
In [Foundry Autopilot](https://learn.microsoft.com/azure/foundry/agents/concepts/autopilot-overview),
one blueprint can be hired independently. Each hire has its own Agent Identity
and linked Agent User. Neither a running container nor an
[Agent 365 registry entry](https://learn.microsoft.com/azure/foundry/agents/concepts/agent-365-integration)
establishes which user Microsoft 365 sees.

Prove the effective Graph subject for a single authenticated message, then
repeat for a second isolated hire. No model turn, business data, replies,
polling, Work IQ, device migration or shared multi-hire process. This is not
an alternative implementation of headless operation.

## Alternatives

- **Keep device and headless operation only.** Lowest cost and no new SDK,
  but cannot establish attribution for a Foundry hire.
- **Host the stdio server or expose it through remote MCP.** Reuses tools
  but brings process-wide identity, delegated fallback and background tasks
  into a different trust boundary. Neither transport supplies a hire binding.
- **Prefer a narrow hosted adapter.** Test the platform's identity contract
  without changing the harness. A prompt agent acting for a signed-in human
  cannot answer this question. Do not restore the
  [retired bot identity](../engineering-history/decisions/006-remove-bot-gateway-mode.md).

## Architecture

Foundry owns its blueprint and infrastructure identity; don't assume import
of a device blueprint. The [hosted token service](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-token-service)
can return a blueprint exchange token bound to the instance. Its audience is
`api://AzureADTokenExchange`, **not Graph**. Neither that token nor a managed
identity token for Azure resources represents the Agent User. Keep #198's
managed-identity federation, desktop certificates and harness Teams tools
calling the body's audit and recipient policy unchanged.

```mermaid
flowchart LR
    P[Approved blueprint] --> A[Hire A]
    P --> B[Hire B]
    A --> HA[Verified turn and binding A]
    B --> HB[Verified turn and binding B]
    HA --> AA[Audit A then agentic exchange A]
    HB --> AB[Audit B then agentic exchange B]
    AA --> GA[Graph me must equal A]
    AB --> GB[Graph me must equal B]
```

1. The operator pins the tenant, instance client ID and Agent User object ID
   from trusted provisioning records. Verify the user subtype and its
   `identityParentId` against the instance **service principal object ID**.
   If no trusted mapping or isolated routing is available, stop. Never
   enroll from the first activity, sender, display name or model input.
2. Verify the inbound signature, issuer, audience and authorized caller.
   Match the agentic user recipient and tenant against that binding before
   requesting credentials. Reject missing or conflicting context.
3. Durably record an attempt under that Agent ID. Request a Graph user
   token through the configured agentic user handler, not human OBO,
   app-only or device credentials. Make one bounded, non-redirecting
   [GET `/v1.0/me?$select=id`](https://learn.microsoft.com/graph/api/user-get?view=graph-rest-1.0).
   Require an exact object-ID match. Record the correlated outcome before
   reporting success to the operator; return no profile or channel reply.
   Discard the turn and token.

The [Python sample](https://github.com/microsoft-foundry/foundry-samples/tree/3504ecb00649f2b1eadc02034da1e1f755f8543e/samples/python/foundry-autopilot-agent)
describes delegated access but calls `Authorization.exchange_token` with a
configured handler. `AGENTIC` alone proves nothing. In
[Agents SDK 1.11.0](https://pypi.org/project/microsoft-agents-hosting-core/1.11.0/)
that call depends on prior turn sign-in. Evaluate direct
`AgenticUserAuthorization.get_agentic_user_token` **after** the gates;
exclude anonymous ingress, early connector token requests, body logging,
typing and acknowledgments. A successful `/me` proves only the subject of
that read, not the grant path or access to any team's data.

## Risks

An incorrect binding could bless a human. Require independent directory and
sign-in evidence. Partition audit by tenant, instance and user; log only
identifiers, operation ID and outcome, never tokens, content or raw errors.
Treat missing audit as failure. A container filesystem is not durable audit.
Device sandbox controls don't transfer: restrict ingress, egress, storage
and telemetry separately. A later Work IQ audience would need separate proof.

## Rollout

After human approval and the sequencing gate, require offline evidence before
any separately authorized disposable-tenant trial. Check the
[quickstart](https://learn.microsoft.com/azure/foundry/agents/how-to/agent-365):
Frontier eligibility, terms, qualifying license and a free seat per hire.
[Resource consumption](https://learn.microsoft.com/office365/servicedescriptions/office-365-platform-service-description/microsoft-365-resources-for-agents)
is not an assignable license. Restrict hiring to testers. Verify admin
approval, delegated `User.Read` only and effective grants; `.default` can
include more. [Developer consent](https://learn.microsoft.com/azure/foundry/agents/concepts/entra-delegated-access-consent)
is not blueprint approval, and neither grants a site's ACL.

On failure or trial completion stop dispatch and hiring, retain audit,
disable both hires, revoke grants and check outstanding token lifetime.
Retire instances and blueprint with the administrator, verify seat recovery,
then remove trial infrastructure. Azure teardown alone leaves hires behind.

## Acceptance tests

- With two concurrent synthetic SDK turns sharing a conversation ID, each
  provider receives only its own binding and Graph scope. Each audit shows
  its own attempt before exchange and matching outcome. A later failed
  exchange cannot reuse the previous token.
- Anonymous, wrong-tenant or swapped recipients cause no exchange. Missing
  consent, a redirect, malformed response, human or other hire's ID never
  pass. Failed initial audit prevents access; failed outcome audit prevents
  success. No sends, polls, leaked content or change to local behavior.
- In an approved trial, correlate each hire's `/me` match with independent
  Entra evidence. Confirm withdrawal blocks fresh access and teardown
  removes both hires. Offline fixtures and HTTP acknowledgments alone
  cannot establish live support.
