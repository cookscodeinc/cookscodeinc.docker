# Organization settings (entry point `organizations`)

Keeps the settings of existing Forgejo organizations in Ansible, so they are written down, reviewed and the same on
a rebuilt server or on another engineer's copy of this setup.

```yaml
forgejo_organizations:
  - name: example
    visibility: public          # public, limited or private
    description: "Example, Inc."
```

For each entry the keys given (`visibility`, `full_name`, `description`, `website`) are compared with Forgejo and
changed only where they differ; keys left out are never touched. A second run changes nothing. The entry point
never creates, renames or deletes an organization: a missing organization is an error, so a typo cannot create a
new one. It runs on the Forgejo host and uses `forgejo_admin_username` / `forgejo_admin_password` (from the Vault)
through the loopback API; nothing is logged.

`REQUIRE_SIGNIN_VIEW` stays on for the whole server, so `public` makes an organization visible to every signed-in
account, not to anonymous visitors. Each repository keeps its own visibility: a private repository stays private
inside a public organization.

Run it with the role's entry point, for example:

```yaml
- name: Keep the Forgejo organization settings
  hosts: docker_forgejo_servers
  tasks:
    - ansible.builtin.include_role:
        name: cookscodeinc.docker.forgejo
        tasks_from: organizations
```
