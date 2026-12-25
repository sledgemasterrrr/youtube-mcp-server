# Owner-device approval for native scheduling

This opt-in broker mode covers one exact existing-video decision. Stage,
standing policy, CLI and the independent Ed25519 queue proof stay unchanged.
No remote enrollment or execution switch is added.

## One-time trust setup

Use a dedicated trusted review origin with HTTPS, port 443, no frames,
third-party scripts or untrusted content. The authenticator verifies the
origin but does not display the release terms. Protect this UI independently
of the queue signer. Require an authenticated owner session and same-origin
CSRF protection. Never automate the device prompt.

An independent owner-controlled registrar must issue a random single-use
registration challenge, verify the WebAuthn creation response for that
exact challenge, origin and RP with presence and user verification required
and ES256, and confirm the credential fingerprint with the owner out of band.
The registrar and enrollment UI remain deployment prerequisites. Never trust
a credential supplied with a schedule request. Only the device holds its key.

In the protected read-only enrollment.json described in ADOPTION.md replace
owner_key with exactly one passkey object. Keep all other pins and qualification
checks. Use these fields from the verified registration.

* rpId is the exact lowercase dashboard hostname without scheme or port.
* id is the credential ID and userHandle is the registered opaque user ID.
* publicKey is the credential public key in COSE ES256 P-256 format.
* counter is the registration signature counter as an integer.

All byte fields use unpadded base64url. Increment since on re-enrollment.
To revoke, disable enrollment and stop new admissions. Preserve the ledger.
Never use the fallback owner_key alongside passkey.

## Dashboard contract

1. Request native_schedule preview as usual. Require publicKey, decision and
   expires (epoch seconds). Render channel, existing video ID, metadata,
   media digest, disclosures and exact UTC public release time as inert text.
   A new preview invalidates the previous challenge for this profile.
2. On an explicit owner click use the following browser operation. Reject
   an expired review or a changed decision. Do not log or persist the assertion.

```js
async function approve(preview) {
  if (window.top !== window || preview.publicKey.rpId !== location.hostname ||
      Date.now() >= preview.expires * 1000) throw Error("Review again")
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(preview.publicKey)
  const credential = await navigator.credentials.get({ publicKey })
  const { id, rawId, type, response } = credential.toJSON()
  return { id, rawId, type, response }
}
```

3. The authenticated backend must acquire the existing fresh exclusive queue
   reservation after the ceremony. Submit once with the original channel,
   video, decision, action set to submit, owner set to the returned object,
   and reservation unchanged from ADOPTION.md. Never fall back to a service
   signature. The broker checks the assertion and reservation before provider
   access and consumes the challenge with the durable held claim. The 30-second
   preview deadline also applies immediately before the conditional write.
   If time runs out before submission, review a new preview. After a possible
   submission, check receipt and reconcile any hold without automatic retry.
