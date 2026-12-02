# SMK HTTPS Certificate Trust Setup

The server now uses an SMK private local CA instead of a self-signed server certificate. This prevents browser certificate warnings **after the SMK Local CA is trusted on the client device**.

## Windows PC
1. Run `start_https.bat` once. It creates `.https\SMK-Local-CA.crt`.
2. Run `install_smk_ca_windows.bat` as Administrator.
3. Restart Chrome/Edge.
4. Open `https://<PC-IP>:8502`.

## Android phone
A private LAN IP cannot receive a public CA certificate such as Let's Encrypt. The phone therefore must trust the SMK local CA.

1. Generate the certificate on the server with `start_https.bat`.
2. Copy `.https\SMK-Local-CA.crt` to the Android phone.
3. Android Settings → Security / More security settings → Encryption & credentials → Install a certificate → CA certificate (wording varies by Android version).
4. Select `SMK-Local-CA.crt` and complete the security confirmation.
5. Close and reopen Chrome.
6. Open `https://<PC-IP>:8502`.

The server certificate includes the detected LAN IP addresses as Subject Alternative Names, so the URL can be the actual IP address without a hostname mismatch.

## Important limitation
No script can make a certificate for a private IP automatically trusted by every browser. Trust must exist on each client. For a fully browser-trusted deployment without installing a private CA, use a real DNS hostname and a publicly trusted certificate/CA; that normally requires a domain and appropriate network routing.
