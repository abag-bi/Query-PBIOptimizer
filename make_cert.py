"""Certificato HTTPS per l'app telefono di QOA (v8.2).

Il telefono permette notifiche push e installazione dell'app solo su HTTPS. Se in azienda c'è già un certificato
per questo server, usa quello (Impostazioni > Accesso e rete > HTTPS). Altrimenti questo script crea:

  data/certs/qoa-ca.crt   autorità QOA: da installare UNA volta sul telefono (anche da https://<server>:<porta>/m/ca.crt)
  data/certs/qoa-ca.key   chiave dell'autorità: resta su questo PC, non va condivisa
  data/certs/qoa.crt/.key certificato del server, firmato dall'autorità, valido 825 giorni (limite iOS)

e imposta ssl_certfile / ssl_keyfile in config.json.  Uso:

  python make_cert.py                          nomi e IP di questo PC rilevati da soli
  python make_cert.py amlsqlbi.ecrmitalia.local 10.0.0.25    aggiunge nomi/IP
  python make_cert.py --no-config              crea i file senza toccare config.json

Rilanciarlo rinnova il certificato del server e mantiene l'autorità (sul telefono non va reinstallata).
"""
from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import socket
import sys
from pathlib import Path

try:
    from query_optimizer.frozen import app_dir
    ROOT = app_dir()
except ImportError:
    ROOT = Path(__file__).resolve().parent


def local_names() -> tuple[list[str], list[str]]:
    names, ips = {"localhost", socket.gethostname().lower()}, {"127.0.0.1"}
    try:
        names.add(socket.getfqdn().lower())
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:   # IP used to reach the network (no packet is sent)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(n for n in names if n), sorted(ips)


def make(out: Path, extra: list[str]) -> dict:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    out.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    ca_crt, ca_key = out / "qoa-ca.crt", out / "qoa-ca.key"
    pem = serialization.Encoding.PEM

    def save_key(path: Path, key):
        path.write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        try:
            path.chmod(0o600)
        except OSError:
            pass

    if ca_crt.exists() and ca_key.exists():
        ca = x509.load_pem_x509_certificate(ca_crt.read_bytes())
        cakey = serialization.load_pem_private_key(ca_key.read_bytes(), password=None)
        new_ca = False
    else:
        cakey = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"QOA local CA ({socket.gethostname()})"[:64]),
                          x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Query Optimizer & Analyzer")])
        ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(cakey.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
              .not_valid_after(now + dt.timedelta(days=3650))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                           key_encipherment=False, data_encipherment=False, key_agreement=False,
                                           encipher_only=False, decipher_only=False), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(cakey.public_key()), critical=False)
              .sign(cakey, hashes.SHA256()))
        save_key(ca_key, cakey)
        ca_crt.write_bytes(ca.public_bytes(pem))
        new_ca = True

    names, ips = local_names()
    for e in extra:
        try:
            ips.append(str(ipaddress.ip_address(e)))
        except ValueError:
            names.append(e.lower())
    names, ips = sorted(set(names)), sorted(set(ips))
    san = [x509.DNSName(n) for n in names] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    key = ec.generate_private_key(ec.SECP256R1())
    # v9.5: il CN ammette al massimo 64 caratteri (nomi di PC in dominio lunghi); quelli completi stanno in subjectAltName
    cn = next((n for n in names if "." in n), names[0] if names else "qoa")
    crt = (x509.CertificateBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn[:64])])).issuer_name(ca.subject)
           .public_key(key.public_key()).serial_number(x509.random_serial_number())
           .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=825))
           .add_extension(x509.SubjectAlternativeName(san), critical=False)
           .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
           .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
           .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=False, content_commitment=False,
                                        data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                                        encipher_only=False, decipher_only=False), critical=True)
           .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(cakey.public_key()), critical=False)
           .sign(cakey, hashes.SHA256()))
    save_key(out / "qoa.key", key)
    (out / "qoa.crt").write_bytes(crt.public_bytes(pem) + ca.public_bytes(pem))   # full chain
    return {"names": names, "ips": ips, "new_ca": new_ca, "cert": out / "qoa.crt", "key": out / "qoa.key", "ca": ca_crt}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Crea il certificato HTTPS per l'app telefono di QOA")
    ap.add_argument("names", nargs="*", help="altri nomi DNS o IP con cui il telefono raggiunge questo PC")
    ap.add_argument("--no-config", action="store_true", help="non modificare config.json")
    ap.add_argument("--trust-this-pc", action="store_true", help="Windows: installa l'autorità QOA tra quelle attendibili dell'utente corrente, così il browser di questo PC non avvisa")
    ap.add_argument("--out", default=None, help="cartella di destinazione (predefinita: data/certs)")
    a = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    from query_optimizer.config import load_config
    cfg = load_config()
    out = Path(a.out) if a.out else Path(cfg.db_path).parent / "certs"
    r = make(out, a.names)
    print(f"Certificato creato: {r['cert']}\n  nomi: {', '.join(r['names'])}\n  IP:   {', '.join(r['ips'])}")
    print(("Nuova autorità QOA: " if r["new_ca"] else "Autorità esistente (già installata sul telefono? non serve rifarlo): ") + str(r["ca"]))
    if not a.no_config:
        from query_optimizer import config_store
        config_store.save({"ssl_certfile": str(r["cert"]), "ssl_keyfile": str(r["key"])})
        print("config.json aggiornato (ssl_certfile, ssl_keyfile). Riavvia QOA.")
    port = cfg.port
    if a.trust_this_pc:
        import subprocess
        if sys.platform.startswith("win"):
            rc = subprocess.call(["certutil", "-user", "-addstore", "Root", str(r["ca"])])
            print("Questo PC ora considera attendibile l'autorità QOA." if rc == 0 else "Installazione non riuscita (hai confermato la finestra di Windows?).")
        else:
            print("--trust-this-pc è pensato per Windows; su altri sistemi importa qoa-ca.crt tra le autorità attendibili.")
    elif sys.platform.startswith("win"):
        print("\nPer non vedere l'avviso del browser su questo PC: python make_cert.py --trust-this-pc")
    print("\nPiù comodo: apri https://localhost:%s/m/setup su questo PC. Mostra due QR code da inquadrare col telefono e controlla che sia tutto a posto." % port)
    host = next((n for n in r["names"] if "." in n), r["ips"][-1] if r["ips"] else "localhost")
    gp = cfg.port + 10 if cfg.ssl_http_port < 0 else cfg.ssl_http_port
    print(f"\nSul telefono:\n  1. apri http://{host}:{gp}/m/ca.crt (HTTP semplice, senza avvisi) oppure copia {r['ca'].name} sul telefono e installalo"
          f"\n     (Android: Impostazioni > Sicurezza > Installa certificato CA; iPhone: Impostazioni > Profilo scaricato,"
          f"\n      poi Generali > Info > Impostazioni certificati attendibili > attiva QOA)"
          f"\n  2. apri https://{host}:{port}/m/ e installa l'app"
          f"\n(apri nel firewall del PC le porte {port} e {gp})")
    if cfg.host in ("127.0.0.1", "localhost", "::1"):
        print("\nAttenzione: QOA ascolta solo su questo PC (host 127.0.0.1). Per il telefono imposta una password e host 0.0.0.0"
              " (Impostazioni > Accesso e rete).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
