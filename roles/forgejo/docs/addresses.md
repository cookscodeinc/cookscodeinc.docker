# Forgejo's two addresses

| Address | Who uses it | Setting |
| --- | --- | --- |
| The one for people | Browsers, clones by name. Forgejo gives it to itself (`ROOT_URL`) and builds every link, clone address, redirect and sign-in with it | `forgejo_external_url` |
| The one for programs on the host | This role, the previews, the Flatpak mirror, the backup, the GitHub sync, and the relays and runners that lead to it | `forgejo_local_url` |

By default both are `http://127.0.0.1:<forgejo_http_port>/`. The local one always stays there: the role signs in over it
as an administrator without encryption, so it must never leave the host. The one for people is either the same address or
an https address, so that nobody signs in over a network without encryption.

## Giving Forgejo a name

A proxy on the host serves the name with a certificate and passes it on to Forgejo (this collection's `nginx` role can).
Then:

```yaml
forgejo_external_url: "https://forgejo.example.com/"
```

and run the `server` entry point. Forgejo starts once more, with the same data. After the start the role asks it for its
address and looks at the cookies a browser gets. It ends with an error when they are not the wanted ones, and names a
`compose.override.yml` beside its Compose file when there is one, because that file wins over the role's settings.

What changes with the name:

- **Cookies** are marked `Secure` (`forgejo_cookie_secure`). A program that signs in to the web pages at the local address
  has to send such a cookie over the loopback address. This collection's own programs do since they have the class
  `LocalCookies`. The run stops before any change while an older one is on this host and names it: the publishers of the
  sites and of the Flatpak mirror (run `pages` and `flatpak_repo` first) and the staging program of the application
  previews (run their play first). The program of `live_site` comes with the collection. Programs of the site's own are
  not looked at.
- **Programs that sign people in with Forgejo** know them by this address. The `vikunja` role moves its accounts
  (`vikunja_forgejo_issuer`); do the same for others, or people get a second account there. Run Forgejo first.
- **The container registry** sends every client to this address for its sign-in, also a client that asked at the local
  one. So each client, the host's image mirror too, has to reach the name and trust its certificate.
- **Hidden e-mail addresses** end in `noreply.<host name>`, and Forgejo finds the author of a commit by them. When such
  commits exist, keep the old ending: `forgejo_noreply_address: "noreply.127.0.0.1"`.
- **Security keys** are bound to the host name and have to be registered again.
- **SSH** does not go through a web proxy and stays on the loopback address (`forgejo_ssh_hostname`).

**The way back** is the same run with `forgejo_external_url` as it was before.

## Sending browsers on

With `forgejo_send_browsers_on: true` a browser that opens a page at the local address goes on to the same page at the
name, also when it is not signed in there. It goes only when the name answers with a certificate it trusts, so the local
address stays usable while the proxy is down. Programs, guest networks and other addresses notice nothing.

Off, the local address shows Forgejo itself. That the proxy answers at the local address in Forgejo's place cannot be
chosen: the programs on the host need Forgejo there.

It is an addition to Forgejo's page templates (`custom/header.tmpl`, mounted from
`<forgejo_base_dir>/send-browsers-on.tmpl`), and Forgejo says that such additions can break with a new version. A refused
addition would cut off every page. So the role looks at a page after each start; when it is not whole, it takes the
addition away again, starts Forgejo without it and ends with an error: only the sending-on is missing then. An addition
the site made at the same place itself is never hidden: the run stops before it touches Forgejo. Tried with 15.0.12 and
17.0.4.
