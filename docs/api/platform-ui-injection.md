# Platform UI injection

An owner publishes a versioned module declaration containing stable module identity, localized title, service kind, sections, owner URLs, status sequence, and optional component states. Platform UI stores and presents the declaration without becoming its domain owner.

The browser bridge accepts only the exact iframe window, exact origin, protocol version, message type, language, stylesheet URL/digest, and bounded refresh status. Tokens and domain commands are never transferred through the bridge.
