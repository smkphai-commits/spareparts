from pathlib import Path
import ipaddress
import socket
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

BASE = Path(__file__).resolve().parent
CERT_DIR = BASE / '.https'
CERT_DIR.mkdir(exist_ok=True)
CA_KEY_FILE = CERT_DIR / 'smk_ca.key'
CA_CERT_FILE = CERT_DIR / 'SMK-Local-CA.crt'
KEY_FILE = CERT_DIR / 'server.key'
CERT_FILE = CERT_DIR / 'server.crt'


def local_ips():
    ips = {'127.0.0.1'}
    try:
        host = socket.gethostname()
        for item in socket.getaddrinfo(host, None):
            addr = item[4][0].split('%')[0]
            try:
                ip = ipaddress.ip_address(addr)
                if ip.version == 4:
                    ips.add(str(ip))
            except ValueError:
                pass
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    return sorted(ips)


def save_key(path, key):
    path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))


def load_or_create_ca():
    if CA_KEY_FILE.exists() and CA_CERT_FILE.exists():
        ca_key = serialization.load_pem_private_key(CA_KEY_FILE.read_bytes(), password=None)
        ca_cert = x509.load_pem_x509_certificate(CA_CERT_FILE.read_bytes())
        return ca_key, ca_cert

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, 'SMK'),
        x509.NameAttribute(NameOID.COMMON_NAME, 'SMK Digital Checklist Local CA'),
    ])
    now = datetime.now(timezone.utc)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(key_cert_sign=True, crl_sign=True, digital_signature=False,
                                     content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    save_key(CA_KEY_FILE, ca_key)
    CA_CERT_FILE.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    return ca_key, ca_cert


ca_key, ca_cert = load_or_create_ca()
ips = local_ips()
server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([
    x509.NameAttribute(NameOID.ORGANIZATION_NAME, 'SMK'),
    x509.NameAttribute(NameOID.COMMON_NAME, 'SMK Digital Checklist Server'),
])
now = datetime.now(timezone.utc)
san = [x509.DNSName('localhost')]
for ip in ips:
    san.append(x509.IPAddress(ipaddress.ip_address(ip)))
server_cert = (
    x509.CertificateBuilder()
    .subject_name(name)
    .issuer_name(ca_cert.subject)
    .public_key(server_key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(minutes=1))
    .not_valid_after(now + timedelta(days=825))
    .add_extension(x509.SubjectAlternativeName(san), critical=False)
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    .sign(ca_key, hashes.SHA256())
)
save_key(KEY_FILE, server_key)
CERT_FILE.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
print('Created trusted-local HTTPS certificate chain:')
print(f'  CA certificate: {CA_CERT_FILE}')
print(f'  Server certificate: {CERT_FILE}')
print('LAN IPs included:')
for ip in ips:
    print(f'  https://{ip}:8502')
print('\nThe Windows server must trust SMK-Local-CA.crt (start_https.bat does this automatically).')
print('Android/client devices must install SMK-Local-CA.crt once to trust this private LAN certificate.')
