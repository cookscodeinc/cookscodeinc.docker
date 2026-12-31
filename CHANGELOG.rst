=================================
cookscodeinc docker Release Notes
=================================

.. contents:: Topics

v1.0.0
======

Release Summary
---------------

This is the initial release of the cookscodeinc.docker collection. Ansible roles for deploying and managing containerized applications.

Minor Changes
-------------

- Add Molecule role contract scenarios and opt-in disposable-target runtime tests.
- Implement GitLab, Guacamole, HAPI FHIR, LibreChat, Mirth Connect and openHAB Compose lifecycles.
- Mirror validated Galaxy collection archives and checksums to GitHub Releases when enabled.
- Preview project documentation locally with Docker Compose and live reload.
- Reconcile shared development tooling, protected CLA storage, documentation, and Galaxy publication.
- Use the shared Cook's Code, Inc. spelling dictionary and align development dependencies with the collection template.
- Validate role defaults and rendered Compose configurations.

Breaking Changes / Porting Guide
--------------------------------

- Existing manually deployed stacks require a reviewed migration before adoption.
- The newly completed roles use explicit credentials and role-owned deployment directories.
- Use the cookscodeinc namespace and updated fully qualified collection names.

Bugfixes
--------

- Keep Ansible lint dependencies compatible with Python 3.11.
- Use role-specific result variable names in the Hello World and Nvidia container checks.
