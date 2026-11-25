// Entrabot's approved upstreams. Results from these servers are delivered; a server added to
// gateway.toml without a rule here has its results withheld.
//
// Their results are not signed with Content Credentials. Trust here comes from this config
// naming the upstreams (Entrabot's own processes), not from a signature.

@id("deliver-entrabot")
permit (principal in Server::"entrabot", action == Action::"deliver", resource);

@id("deliver-workiq-mail")
permit (principal in Server::"workiq-mail", action == Action::"deliver", resource);

@id("deliver-workiq-files")
permit (principal in Server::"workiq-files", action == Action::"deliver", resource);
