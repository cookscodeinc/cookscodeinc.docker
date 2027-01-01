# Apache Guacamole

Runs [Apache Guacamole](https://guacamole.apache.org/) (browser access to desktops over RDP, VNC and SSH) as a
Compose stack: `guacd`, PostgreSQL and the Guacamole web application, from the official matching images. The
database is initialized from the image's own schema. Every setup below is an option of this one role; the default
is the plain stack on loopback with logins in Guacamole's own database.

A new Guacamole has the administrator `guacadmin` with the password `guacadmin`. Set `guacamole_admin_password`, and the
role puts your password in its place; as soon as other machines can reach Guacamole the role insists on it (see "The
administrator's password"). Only when you leave it empty, with everything on a loopback address: change the password
yourself at the first login. See https://guacamole.apache.org/doc/gug/guacamole-docker.html.

## Setups

| Setup | Variables |
| :--- | :--- |
| Logins in Guacamole's database, behind a central reverse proxy (default) | none |
| Logins from LDAP (connections can be stored in the directory too) | `guacamole_auth_type: "ldap"`, `guacamole_ldap` |
| Duo two-factor login (with database or LDAP logins) | `guacamole_duo_enabled`, `guacamole_duo`, `guacamole_duo_client_secret` |
| Bundled nginx with HTTPS and a self-signed certificate | `guacamole_proxy_enabled: true` |
| Bundled nginx with HTTPS and a purchased certificate | `guacamole_proxy_enabled: true`, `guacamole_proxy_certificate_file`, `guacamole_proxy_key_file` |
| File transfer through a shared folder | `guacamole_drive_enabled: true` |
| Session recordings, played back from the history | `guacamole_recording_enabled: true` |

The setups combine freely, for example LDAP + Duo + bundled nginx with a purchased certificate.

### The administrator's password

```yaml
guacamole_admin_password: "{{ vault_guacamole_admin_password }}"   # 16 characters or more, from the Vault
```

It is the password of Guacamole's own administrator `guacadmin`, who also exists beside LDAP and Duo logins. When it is
empty and `guacamole_bind_ip` (or `guacamole_proxy_bind_ip` with the bundled proxy on) is not a loopback address, the run
stops before it changes anything and says what to set. Behind a central reverse proxy Guacamole listens on loopback, so
the role cannot see that others reach it: set the password there too.

After every start of the stack the role signs in on this host, through Guacamole's own interface. It tries the standard
password only when the account in Guacamole's database does not accept `guacamole_admin_password` (a `guacadmin` in your
directory is another account):

| `guacamole_admin_password` | The standard password | What the run does |
| :--- | :--- | :--- |
| works | not tried | nothing |
| is not accepted | works | sets `guacamole_admin_password` and signs in with it |
| is refused, or cannot be checked because Duo does not answer | is refused | nothing; it says so and goes on |
| is not accepted | neither works nor is refused, or cannot be changed | stops, with the answers in the message |

The official image has a guard of its own against guessed passwords: after five refused sign-ins from one address it
answers every sign-in from there with HTTP 429 for five minutes. An ordinary run, which finds `guacamole_admin_password`
in place, makes no refused sign-in; when others have set off the guard for this host's address, the run says that it could
not check the password, goes on with a database that the role has looked at before, and stops with any other.

Where other machines are to reach Guacamole, or Duo is on, the role starts a new database closed first, and also an
installed one that it has not looked at yet: on `127.0.0.1` only, without the bundled proxy and without Duo, which would
not let the role in. When the password is set, the same run starts the stack again as configured. So a new installation
never answers another machine while it has the standard password, and a run that stops halfway leaves it closed.
`<base_dir>/admin-password-set` holds the creation time of the database volume that the role has looked at, and no
password.

To change the password later, sign in as `guacadmin`, change it on the page Settings, Preferences, and then put the new one
into the Vault. The role does not know the old password, so a new value of the setting alone changes nothing; the run
says so. When you changed the password by hand before you had this setting, set it to that password.

### LDAP

Guacamole's LDAP extension checks the user's password against the directory; the database keeps connections,
groups and permissions (and `guacadmin`). Optional keys are left out of the configuration when empty.

```yaml
guacamole_auth_type: "ldap"
guacamole_ldap:
  hostname: "ldap.example.com"
  port: 636
  encryption_method: "ssl"            # ssl (636), starttls (389) or none (389, password in clear text)
  user_base_dn: "ou=people,dc=example,dc=com"
  config_base_dn: "ou=computers,dc=example,dc=com"   # connections stored as guacConfigGroup entries
  group_base_dn: "ou=groups,dc=example,dc=com"
  username_attribute: "uid"
  group_name_attribute: "cn"
  search_bind_dn: ""                  # set when users are not all directly under user_base_dn
guacamole_ldap_search_bind_password: "{{ vault_guacamole_ldap_search_bind_password }}"
guacamole_ldap_ca_certificate_file: "/etc/ldap/certs/ca.pem"   # only for a directory with a private CA
```

Guacamole runs on Java, which refuses a directory certificate signed by a private CA. With
`guacamole_ldap_ca_certificate_file` the role copies that CA into `<base_dir>/trust`, builds a trust store from the
Guacamole image's own Java CAs plus that CA (so public CAs, such as Duo's, stay trusted), and points the web
application at it. It is rebuilt when the CA file changes and when the Guacamole image changes (a new tag or a
re-pulled one), so the public CAs follow the image. With `guacamole_pull_images: true` the role pulls the image first,
so a newer image and its trust store come in the same run.

### Duo

Create a Duo "Web SDK" application. `redirect_uri` is the exact https address users open Guacamole at (the
bundled proxy's address, or the central proxy's). Guacamole 1.6 uses Duo's Universal Prompt: the client ID and
client secret replace the integration, secret and application keys of earlier releases.

```yaml
guacamole_duo_enabled: true
guacamole_duo:
  api_hostname: "api-XXXXXXXX.duosecurity.com"
  client_id: "DIXXXXXXXXXXXXXXXXXX"
  redirect_uri: "https://guacamole.example.com/"
  auth_timeout: 5
  bypass_hosts: []        # addresses or subnets that skip Duo
  enforce_hosts: []       # addresses or subnets that must use Duo (wins over bypass_hosts)
guacamole_duo_client_secret: "{{ vault_guacamole_duo_client_secret }}"
```

### Bundled HTTPS proxy

nginx listens on `guacamole_proxy_bind_ip:guacamole_proxy_port` and serves Guacamole at `/`. With
`guacamole_proxy_certificate_file` and `guacamole_proxy_key_file` (files already on the host, such as a purchased
certificate with its chain) those are copied to `<base_dir>/ssl/guacamole.crt` and `<base_dir>/ssl/guacamole.key`.
Otherwise the role makes a self-signed certificate for `guacamole_proxy_server_name`, in
`<base_dir>/ssl/guacamole-self-signed.crt` and `<base_dir>/ssl/guacamole-self-signed.key`, and remakes it when it
expires within `guacamole_proxy_self_signed_renew_days` or when `guacamole_proxy_server_name` changes. That setting may
hold several names and addresses with spaces between them; the certificate is valid for each of them (they are its
alternative names, the only place where browsers look), and a certificate without them is remade at the next run. The
web application also logs the real client address (`REMOTE_IP_VALVE_ENABLED`), which Duo's host lists need: nginx passes
on the address that the connection comes from, and never one that the visitor's own request names. Leave the proxy off
when a central reverse proxy fronts Guacamole.

`guacamole_proxy_client_max_body_size` limits the size of one file that somebody uploads into a session in the browser.

Switching it off removes, at the next run, its container (which closes its port) and the three files that the role makes
for it: `<base_dir>/nginx/guacamole.conf` and the self-signed certificate with its private key. The folders
`<base_dir>/nginx` and `<base_dir>/ssl` go too when they are empty then. Every other file in them stays, and the run does
not mention it: the copy of a certificate you supplied, with its private key, whether the two file settings are still set
or not, and whatever you put there yourself. Delete those when you no longer need them, or run `teardown`.

When the two file settings are emptied while the proxy is on, nginx serves the role's own self-signed certificate from
that run on. The copy of the supplied one stays in the folder, unused.

```yaml
guacamole_proxy_enabled: true
guacamole_proxy_bind_ip: "0.0.0.0"
guacamole_admin_password: "{{ vault_guacamole_admin_password }}"   # required with this address
guacamole_proxy_server_name: "guacamole.example.com"
guacamole_proxy_certificate_file: "/etc/pki/tls/certs/guacamole.crt"
guacamole_proxy_key_file: "/etc/pki/tls/private/guacamole.key"
```

### File transfer and recordings

- `guacamole_drive_enabled`: `<base_dir>/drive` is mounted in `guacd` as `/drive`. In a connection, enable the drive
  and set its path to `/drive`.
- `guacamole_recording_enabled`: `<base_dir>/recordings` is written by `guacd` and read by the web application, which
  plays recordings back from the connection history. In a connection, set the recording path to
  `${HISTORY_PATH}/${HISTORY_UUID}`.

The two containers run as different users. At every run the role asks the images which user and group that is (it starts
`id` in a container of each image that is then removed), so there is no number to set, also with images of your own:

| Folder | Owner | Group | Mode | In the official 1.6.0 images |
| :--- | :--- | :--- | :--- | :--- |
| `<base_dir>/drive` | the user of `guacd` | the group of `guacd` | `0750` | 1000:1000 |
| `<base_dir>/recordings` | the user of `guacd` | the group of the web application | `2750` | 1000:1001 |

A run that finds these two folders with another owner corrects them. It changes the folder itself and nothing in it: every
recording and every transferred file keeps its content, owner and mode. So a file that you put into `drive` yourself has
to be readable for guacd's user. After a change to images that run as other users, the web application may not be allowed
to read the recordings made before; they are still in the folder. A run with `--check` starts no container, so it does
not report a wrong owner.

Guacamole names a recording's folder after the number of the history entry, and a new database counts from 1 again. After
a `teardown` that keeps the recordings and a new installation, new sessions therefore land in the old folders, as
`session.1`, and the new history entry lists the old recording too. Nothing is overwritten. Move the old recordings
somewhere else before the new installation to keep the two apart.

## Role Variables

| Variable | Type | Description / Choices | Default |
| :--- | :--- | :--- | :--- |
| `guacamole_state` | str | Container lifecycle state. Choices: present, absent, teardown. | `"present"` |
| `guacamole_debug` | bool | Display non-sensitive configuration. | `false` |
| `guacamole_container_engine` | str | Supported Compose engine. Choices: docker. | `"docker"` |
| `guacamole_base_dir` | path | Absolute role-owned deployment directory, written without `//`, `/./`, `/../` and a slash at the end (anything else is refused). | `"/opt/guacamole"` |
| `guacamole_bind_ip` | str | Host bind address for the web application's port. | `"127.0.0.1"` |
| `guacamole_pull_images` | bool | Pull images before starting the stack. | `false` |
| `guacamole_restart_policy` | str | Container restart policy. Choices: no, always, on-failure, unless-stopped. | `"unless-stopped"` |
| `guacamole_docker_image` | str | Guacamole web application image repository. | `"guacamole/guacamole"` |
| `guacamole_docker_tag` | str | Matching Guacamole and guacd release tag. | `"1.6.0"` |
| `guacamole_guacd_image` | str | guacd image repository. | `"guacamole/guacd"` |
| `guacamole_db_image` | str | PostgreSQL image. | `"postgres:16-alpine"` |
| `guacamole_db_name` | str | Database name. | `"guacamole_db"` |
| `guacamole_db_user` | str | Database user. | `"guacamole_user"` |
| `guacamole_db_password` | str | Required database password (at least 16 characters, Vault). | `""` |
| `guacamole_port` | int | Published HTTP port of the web application. | `8080` |
| `guacamole_admin_password` | str | Password of the administrator `guacadmin` (at least 16 characters, Vault), set in place of the standard one. Required when `guacamole_bind_ip`, or `guacamole_proxy_bind_ip` with the proxy on, is not a loopback address. | `""` |
| `guacamole_teardown_remove_data` | bool | teardown also deletes the recordings and drive folders (user data). | `false` |
| `guacamole_auth_type` | str | Login source; LDAP adds directory logins to the database. Choices: postgresql, ldap. | `"postgresql"` |
| `guacamole_ldap` | dict | LDAP settings (above). | hostname, user_base_dn and optional keys empty; port 636; ssl |
| `guacamole_ldap_search_bind_password` | str | Password of `guacamole_ldap.search_bind_dn` (Vault). | `""` |
| `guacamole_ldap_ca_certificate_file` | path | CA certificate on the host that signed the directory's certificate; added to Java's trusted CAs. | `""` |
| `guacamole_duo_enabled` | bool | Require Duo two-factor login. | `false` |
| `guacamole_duo` | dict | Duo application settings (above). | empty, auth_timeout 5 |
| `guacamole_duo_client_secret` | str | Duo client secret, 40 characters (Vault). | `""` |
| `guacamole_drive_enabled` | bool | Shared file transfer folder `<base_dir>/drive`. | `false` |
| `guacamole_recording_enabled` | bool | Session recordings in `<base_dir>/recordings`. | `false` |
| `guacamole_log_max_size` | str | Largest container log file before it rotates. Every container uses Docker's `json-file` log driver, whatever Docker's own default is. | `"10m"` |
| `guacamole_log_max_file` | int | Rotated container log files kept per service. | `5` |
| `guacamole_proxy_enabled` | bool | Bundled nginx with HTTPS in front of Guacamole. | `false` |
| `guacamole_proxy_image` | str | nginx image for the bundled proxy. | `"nginx:1.28-alpine"` |
| `guacamole_proxy_bind_ip` | str | Host address the bundled proxy listens on. | `"127.0.0.1"` |
| `guacamole_proxy_port` | int | Host HTTPS port of the bundled proxy. | `443` |
| `guacamole_proxy_server_name` | str | Proxy server name and self-signed certificate name. | `"localhost"` |
| `guacamole_proxy_client_max_body_size` | str | Largest file that can be uploaded in the browser through the proxy, as an nginx size (`500m`, `1g`); `0` is no limit. | `"1g"` |
| `guacamole_proxy_certificate_file` | path | Certificate (with chain) on the host; empty makes a self-signed one. | `""` |
| `guacamole_proxy_key_file` | path | Private key on the host for that certificate. | `""` |
| `guacamole_proxy_self_signed_days` | int | Validity of the self-signed certificate, in days. | `365` |
| `guacamole_proxy_self_signed_renew_days` | int | Remake the self-signed certificate this many days before it expires (or when the name changes); 0 never remakes it. | `30` |
| `guacamole_preflight_refuse_other_installations` | bool | Stop a first installation when another Guacamole container or volume is in Docker. | `true` |
| `guacamole_preflight_min_free_disk_mb` | int | Least free room for Docker, in MiB, while an image is still missing; 0 turns the look off. | `5120` |
| `guacamole_preflight_min_free_memory_mb` | int | Least available memory, in MiB, for a first installation; 0 turns the look off. | `1024` |
| `guacamole_preflight_registry_timeout` | int | Seconds to reach a missing image's registry; 0: no look (Docker uses a proxy or mirror). | `10` |
| `guacamole_preflight_directory_timeout` | int | Seconds to reach an LDAPS directory and check its certificate; 0 turns the look off. | `10` |

## States

- `present`: writes `<base_dir>` (Compose file, schema, and the drive, recordings, nginx, ssl and trust folders that
  the enabled options use) and starts the stack, with `guacamole_admin_password` first for this host alone where that is
  needed.
- `absent`: stops and removes the containers, also that of a bundled proxy that was switched off. Every volume (the
  database) and every file in `<base_dir>` stays.
- `teardown`: removes the containers and the Compose volumes (the database), and then everything in `<base_dir>` but the
  user data: session recordings (`<base_dir>/recordings`) and transferred files (`<base_dir>/drive`) stay, with the
  ownership marker, so a later install uses the folder again. When there are none, the whole `<base_dir>` goes. Set
  `guacamole_teardown_remove_data: true` to delete them too, together with the whole `<base_dir>`, in the first teardown
  or in a later one. Back them up first. Certificate files that you supplied are left where they are, unless you keep
  them inside `<base_dir>`: that folder is the role's, so keep your own files outside it.

`absent` and `teardown` find the stack by its project name, `cookscodeinc-guacamole`, so they also work when the Compose
file was lost. When Docker still has something of the stack afterwards (a container; for `teardown` also a volume), or
`<base_dir>` is not there although the stack is, they stop, name it, say how to go on and delete no file.
The project name is not a setting: a run that is given another `guacamole_compose_project` with `-e` stops before it
changes anything, because it would remove another stack.

One role-managed stack per host is supported. An existing directory not made by this role is never adopted. Back up
before changing image tags or running teardown.

## What is checked before anything changes

`tasks/preflight` runs before the role touches the host or its Docker. It only reads, finds everything that is in the
way, and stops once, naming all of it with the settings concerned. (The state, the folder and the project name are
checked first and stop at once: the looks depend on them.) A run stops when

- a setting cannot work: passwords, the folder, LDAP, Duo, the proxy, ports, addresses, sizes;
- `<base_dir>` is there and the role did not make it;
- a file named by `guacamole_ldap_ca_certificate_file`, `guacamole_proxy_certificate_file` or `guacamole_proxy_key_file`
  is not on the host (a link counts as the file it leads to), the CA file holds no certificate, or the proxy's
  certificate and key do not belong together;
- the role has to make the certificate and the host has no `openssl`;
- another program holds `guacamole_port` or `guacamole_proxy_port` on their addresses, or the host does not have these
  addresses. The ports of the role's own running stack do not count, and it does not matter whether the host has Docker
  yet;
- the directory that `guacamole_ldap` names (encryption `ssl`, with a CA file) does not pass with that CA;
- an image is missing and its registry cannot be reached, or Docker's folder has less than
  `guacamole_preflight_min_free_disk_mb` free.

Where the role has not installed Guacamole yet, it also stops when another Guacamole container or volume is in Docker,
when the role's own database volume is there without its folder and without a container of the stack, when the directory
cannot be reached, or when less than `guacamole_preflight_min_free_memory_mb` is available. An installed stack is not
held up by these. Docker itself does not have to be there: the role installs it after the looks. What a stopped Docker
holds cannot be seen.

```yaml
guacamole_preflight_refuse_other_installations: false   # run beside another Guacamole
guacamole_preflight_registry_timeout: 0                  # Docker reaches the registry through a proxy or mirror
```

A run with `--check` makes the same checks, changes nothing and goes to its end, also where Guacamole is not installed
yet. What a real run would make is reported as `changed`; about the containers it says only that they would start, because
Docker Compose needs the file that such a run does not write. On a host without Docker it stops in
`cookscodeinc.pkgs.docker_ce`.

What nobody can know before it happens, and what the host looks like when the run stops there:

| The run stops when | Then there is |
| :--- | :--- |
| `cookscodeinc.pkgs.docker_ce` cannot fetch or start Docker | see that role; nothing of Guacamole |
| an image cannot be fetched, or the disk is full | Docker, and `<base_dir>` with the files made so far; no container on the first run, the old stack on a later one |
| Docker Compose cannot start a container, for example because a port was taken a moment ago | the same, and the containers that did start |
| the database volume of an earlier installation has another `guacamole_db_password` | a stack that runs and lets nobody in. Without `guacamole_admin_password` the run ends well |
| Guacamole does not answer, or its administrator's password cannot be set | a new database answers this host alone; the message says so |

When the cause is gone, the next run of the role finishes it in each case. Apart from the look above, the run does not
notice a directory that does not answer or refuses the settings: it ends well, and the logins fail. The look at the
ports counts running containers, so a container that is stopped now can still take a port later. The four images take
about 1.3 GB.

`absent` and `teardown` install nothing. When the stack is there and Docker does not answer, they stop and say what is
left.

## Requirements

- Docker with the Compose plugin and `community.docker`. The role includes `cookscodeinc.pkgs.docker_ce` for `present`,
  after its own checks; `absent` and `teardown` install nothing.
- A `cookscodeinc.utils` whose `container_engine` role has the option `container_engine_remove_orphans`. An older one
  ignores it without a message: a bundled proxy that is switched off then keeps running until `absent` or `teardown`, and
  one that runs already keeps running while the stack starts closed. A run with `--check` before the first installation
  needs one that lets a missing Compose file pass in a dry run.
- `openssl` on the host when the bundled proxy makes its self-signed certificate; Python's `ssl` module, which every
  Python has, looks into the certificates.
- Docker access to the Guacamole image when `guacamole_ldap_ca_certificate_file` is set (the trust store is built
  with the image's own `keytool`).
- `sh` and `id` in the images, as in the official ones, when `guacamole_drive_enabled` or `guacamole_recording_enabled` is
  set (this is how the role learns their users).

## Testing

- `tests/test_new_compose_roles.py` renders the default stack and checks loopback-only ports, named volumes and the
  shared database password.
- `tests/test_guacamole_setups.py` renders each setup (LDAP, Duo, bundled proxy with either certificate, drive,
  recordings, log rotation, the LDAP CA trust store) and checks the environment, mounts and ports, and that the
  role's tasks validate the settings each setup needs.
- `tests/test_nginx_self_signed_certificate.py` runs the proxy's certificate tasks with real Ansible and real
  `openssl` in a scratch folder: first certificate, repeat, renewal, new names, one without alternative
  names, a supplied certificate; a TLS client checks the names.
- `tests/test_guacamole_lifecycle.py` runs the whole role with real Ansible in a scratch folder, with a stand-in that
  keeps Docker's containers and volumes as a list: every line of the proxy's nginx site, the proxy switched off beside
  files the role did not make, `absent` and `teardown`, also without the Compose file and with something that Docker
  does not let go, `teardown` twice and with the data, the refused settings, the owners of the drive and recordings
  folders (from the images, also corrected on an installed stack), and what is read from a newly pulled image. Another
  stack on the same machine has to survive every step. The tests are not root, so a stand-in writes down the owner
  that the role gives a folder.
- `tests/test_guacamole_preflight.py` runs the whole role where it cannot finish, with real listeners on this computer:
  each condition of `tasks/preflight` stops it before the role of Docker runs, with a message that names the setting, and
  the role's own running stack is not in its way.
- `tests/test_guacamole_looks.py` runs the whole role with the looks switched on: all obstacles are named in one stop
  and nothing changes, a free host goes on, and an installed stack is not held up.
- `tests/test_guacamole_admin_password.py` runs the whole role on the same scratch machine beside a small web server that
  answers like Guacamole's interface: the closed first start, with the bundled proxy and Duo too, the repeat, a new
  database, the standard password that came back, a password that cannot be set, one that was set by hand, and the
  addresses that are refused without a password.

## Example

```yaml
- name: "Deploy Apache Guacamole"
  ansible.builtin.include_role:
    name: "cookscodeinc.docker.guacamole"
```

The collection ships a play for this role. Run it, and remove the role's work again:

```shell
ansible-playbook cookscodeinc.docker.guacamole -K
ansible-playbook cookscodeinc.docker.guacamole -K -e "guacamole_state=absent"
```

## Author Information

Maintained by **Jared W. Cook** as part of the core infrastructure and container management ecosystem.
