# `deployment/admin/`

The IAM configuration: three custom roles, and the bindings that are safe to keep in code. Applied rarely, by a project admin, and separately from
everything else in `deployment/`.

This file explains *why* it is separate, because the separation is load-bearing in three
different directions and none of them is obvious from the `.tf` files alone.

---

## The three separations

| | Lives in git, under Tofu | Lives outside, out of band |
|---|---|---|
| **Capability** | what a role *can do* — `roles.tf` | — |
| **Roster** | — | who *holds* a role — the project IAM policy |
| **Privilege to apply** | this module, needing `setIamPolicy` | later modules such as `envs/` — needing none |

Each row is a deliberate cut. Read on for why each one is where it is.

---

## 1. Capability is code. Roster is not.

**The roles are the durable, reviewable artifact. Who holds them is not.**

Before this module existed, access was granted by hand and the role was unnamed, so
nobody could answer "what can a read-only user do?" — and the answer turned out to be wrong
in both directions: a power user could not run `list-artifacts`, a command still only planned (`storage.buckets.list`
denied) while a read-only user who only needed to query a datastore may have held far more.

`roles.tf` fixes that half. Every permission in it was derived by running the tooling and
reading the 403, not guessed, and the comments record which run demanded which permission.
That is what makes the create/delete split real rather than aspirational:
`tfaPowerUser` genuinely cannot delete a corpus, because the permission is absent
from the role rather than merely absent from the documentation.

The roster half stays out of the repository, and that is not a compromise — it is the
better design for three independent reasons.

### It cannot go in git, because of PII

This repository is public. A contributor's Google account is a personal email address.
`terraform.tfvars` is gitignored and must stay so, which means anything Tofu needs to know
about a person can only reach it through a file that is never committed.

It is tempting to argue that the most dangerous role's membership at least belongs in a
reviewable diff. It cannot: the only file that could carry it is never committed, so the
reviewability would be imaginary while the addresses would be real, sitting one
`git add -f` from publication. Review the *roles* in git; audit the *roster* in the IAM
policy and the Admin Activity log.

### It should not go in Tofu, because Tofu converges

`google_project_iam_member` is convergent: a principal Tofu binds must be present in the
configuration at *every* apply, or the next apply removes them.

So a Tofu-managed roster has to live somewhere Tofu reads. Git is out, per the above,
which leaves a laptop-local gitignored tfvars — and then a second admin's apply silently
de-provisions everyone the first admin added. That is precisely the "concurrency breaks"
failure this project already documented for corpus generations, reappearing in IAM, where
the cost is people losing access rather than a rebuildable artifact being lost.

### The place it does live is better audited than a file

`SetIamPolicy` is an Admin Activity write. Admin Activity logging is always on, free, and
cannot be disabled. Every grant and every revoke is therefore permanently recorded with
who performed it and when — a stronger record than a tfvars file on someone's laptop, and
the same record whether the grant came from this repository's tooling or from a click in
the console.

### How the roster is actually managed

Onboarding is two commands run by two different people, and the order matters:

    # the contributor, once they have signed in with `mise run //:gcloud-login`
    mise run //backend:whoami          ->  user:someone@gmail.com

    # a project admin, pasting that line verbatim
    mise run //deployment:grant user:someone@gmail.com
    mise run //deployment:grant user:someone@gmail.com --role power-user
    mise run //deployment:grant user:someone@gmail.com --expires 90
    mise run //deployment:grant user:someone@gmail.com --expires never
    mise run //deployment:grant user:someone@gmail.com --revoke
    mise run //deployment:list-access

`list-access` also shows who can grant access: Owner and the other built-in roles that can
change the project policy.

**Why the contributor reports their own identity, rather than the admin being told an
address.** This is the part of onboarding that would otherwise want an invite system --
mail a secret to the address, have the person send it back -- and the handoff above is
stronger than one on both counts that motivates the idea.

*Control of the account.* An emailed secret proves someone can read mail at an address.
Mail is forwarded, aliased, and shared. `whoami` prints the `email` claim from a token
Google has just issued, so it proves they hold working credentials for the account GCP
will actually authenticate.

*Typos.* The handoff does not detect a mistyped address, it removes the opportunity to
make one: nobody types the address, it is machine-generated and pasted. And an invite
flow would make that failure mode worse rather than better. Today a typo **fails closed**
-- `someone@gmial.com` binds, matches nobody, grants nothing, and is inert. Mailing a
redeemable secret to a mistyped-but-real address **fails open**. Gmail also ignores dots
and honours `+tags`, so a whole class of address typos would be delivered anyway and the
check would pass having established nothing.

The general principle: we do not own the identity system here, Google does, so
verification is delegated to it rather than reimplemented beside it.

### Expiring grants

Every grant expires unless `--expires never` is given, so someone who has
moved on loses access without anybody having to remember to revoke it. The binding carries
a `request.time` condition. The default is 365 days, and 1 day for `tfaCorpusJanitor`, which
is granted for one task. An explicit `--expires` applies to every role in the stack.

**Renewing is the same command again.** It adds a binding with a later date, and access
lasts until the latest one. It therefore cannot shorten access: revoke first, then grant
again. Old bindings stay in the policy, marked `superseded` by `list-access`, until the
role is revoked. There is no automatic reminder, so run `list-access` now and then and
look for `expires soon`.

`--expires never` makes a permanent grant, for the cases that should be deliberate.

**This cannot lock out the administrators.** `grant` does not bind Project IAM Admin or
Owner, so nothing here puts a date on them, and their holders can grant any role again.
Keep those bindings without an expiry.

`--revoke` passes `--all`, so it removes a binding whether or not it carries a condition;
a revoke that named no condition would report success while leaving an expiring grant in
place.
`grant` wraps `gcloud projects add-iam-policy-binding` with the role names from this
module, validates the principal, refuses if the role does not exist yet (pointing at
`apply-admin` instead of reporting a confusing typo), and requires a typed confirmation
for `admin`. It needs `resourcemanager.projects.setIamPolicy`, which a
`projectIamAdmin` holder or Owner already has — no elevation.

**It binds a role to an identity that already exists; it never creates one.** There is no
such thing as creating a user in GCP — a Google account is made by the person at
accounts.google.com and merely *referenced* by an IAM policy. The same is true of a group,
which must already exist at groups.google.com. Nothing here creates an identity.

That has a failure mode worth knowing: **a typo binds nobody and reports success.** GCP
does not verify that an address corresponds to a real account, and the task validates only
its syntax. The result is a binding in the policy that never matches anyone, a contributor
still getting 403s, and an admin looking at a grant in the console that appears correct.

Nothing on the granting side can close that gap. The only proof is the person signing in,
which is why the task ends by asking for it:

    gcloud auth application-default login
    mise run //backend:gcloud-login-check

Until that passes, treat the grant as unverified.

---

## 2. Additive bindings, or hand assignment and IaC cannot coexist

`bindings.tf` uses `google_project_iam_member` — never `_binding`, never `_policy`.

All three resources exist and look interchangeable:

| Resource | Authoritative over | Effect on a hand-made grant |
|---|---|---|
| `google_project_iam_policy` | the entire project policy | **deletes every binding not in this file** |
| `google_project_iam_binding` | one role | **evicts every other member of that role** |
| `google_project_iam_member` | one (role, member) pair | leaves everything else alone |

This project's IAM was set up by hand and has never been under IaC, so either of the first
two would destroy access on the first apply. `_member` is the only safe choice.

That is not merely a migration concern that expires once things settle. **It is what makes
section 1 possible at all.** A grant made in the console is not in Tofu state, so an apply
neither knows nor cares about it. Hand assignment and IaC coexist by construction —
capability managed as code, roster managed live, neither fighting the other.

---

## 3. Applying this module is admin-equivalent, so nothing else may need it

Applying `admin/` needs `iam.roles.create` and `resourcemanager.projects.setIamPolicy`
together. The second is the significant one: **anyone who can set the project IAM policy
can grant themselves anything**, so "may apply the IAM config" is admin-equivalent in blast
radius even though neither role is literally Owner.

Verified against the IAM API rather than the documentation:

| Role | `iam.roles.create` | `projects.setIamPolicy` |
|---|---|---|
| `roles/resourcemanager.projectIamAdmin` | no | **yes** |
| `roles/resourcemanager.organizationAdmin` | no | **yes** |
| `roles/iam.roleAdmin` | **yes** | no |

No single predefined role short of Owner holds both, so a `projectIamAdmin` holder fails on
the first `google_project_iam_custom_role` having created nothing.
`mise run //deployment:apply-admin --elevate` closes that gap by granting the missing
roles for the length of the apply and dropping them afterwards — see the root
[README](../README.md) for what that does and why it is not a loophole.

**The consequence for everything else in `deployment/` is the point of this separation.**
Because every `setIamPolicy` call in the project lives in this one rarely-applied module,
applying later modules such as `envs/<name>/` needs no privilege *this* module grants. So a
compromised power user laptop, or a bad plan in an operational module, cannot escalate
privileges — the worst it can do is break the environment it already governs. That is
narrower than "needs no privileges at all": a power user applying such a module still needs
its own deploy-time permissions.

---

## The roles, and where the line is drawn

| Role | For | Adds |
|---|---|---|
| `tfaReadOnly` | anyone running the app or an evaluation locally | query datastores and call the model — read only |
| `tfaPowerUser` | whoever provisions scratch artifacts | create buckets/datastores/apps, upload; promote *(planned)* |
| `tfaCorpusJanitor` | granted for one task, then removed; lapses after a day by default | delete by hand, including promoted artifacts; restore a soft-deleted bucket |

**The three roles are layers, not bundles.** `tfaReadOnly` is the base every
person holds; the other two carry only what they add on top of it. A power user holds two
roles, and reads the corpus through the read-only one. IAM allow policies are additive,
so the effective set is the union, and `mise run //deployment:grant` binds the whole stack
in one command — `--role power-user` grants both.

The layering is there for `tfaCorpusJanitor`, which is meant to be held briefly and handed
back. Peeling off one layer returns someone to ordinary access; revoking a self-contained
superset would strip their day-to-day permissions with it, and a revoke that breaks
somebody's laptop is a revoke that gets postponed. So `--revoke` removes only the layer
named, while `--expires` dates every layer the grant binds. That also
means a bare `--role read-only --revoke` is not full offboarding on its own for someone
who was also granted a higher layer — it leaves that layer bound. Fully offboarding them
takes one revoke per layer they hold, highest first (see the root
[README](../README.md#3-nothing-role-assignment-stays-manual-on-purpose)).

**The roles follow the scripts, so the corpus can be managed without the Google Cloud
console.** Building a corpus is scripted: `upload-to-gcs`, `create-datastore-gcs` and
`create-app-gcs` in `backend/`. Each run takes its documents from a clone of this
repository and repeats the same steps, which clicking through the console does not.
`tfaPowerUser` is the access those scripts need. This is partial automation: listing,
promoting and collecting artifacts have no script yet.

**The split is drawn at destruction, not at convenience.** A power user can create
anything, and promote artifacts once that is built, but cannot delete directly. Routine collection is left to
the reaper, a scheduled job that is not built yet and will bring its own role. Until then,
`tfaCorpusJanitor` is the only role here that can delete.

**Why a power user can create but not delete.** The two mistakes do not cost
the same. An unwanted artifact costs storage until it is collected, and the planned
promotion can only make one live longer. A deletion can take down the corpus an environment is
serving, and IAM cannot tell that corpus from a scratch one. It is also hard to undo:
datastores and apps have no soft delete. Leaving out `storage.objects.delete` has a second
effect: an upload into an artifact that already has objects fails rather than replacing
them, so a corpus is built fresh and not changed in place.

**That line is narrower than it sounds.** `tfaPowerUser` and
`tfaCorpusJanitor` both hold `storage.buckets.update` at project scope, which can add a
bucket lifecycle rule that deletes its objects immediately — functionally equivalent to
the delete permission each role deliberately withholds, and not limited to the corpus
buckets any of them is meant to touch (`tfaPowerUser`'s `storage.objects.get` has
the same project-wide reach, and would read OpenTofu state). A *positive* resource
condition can't close this: these roles mix `storage.*` with `discoveryengine.*`
permissions, and scoping the binding to "corpus buckets only" would need a bucket-naming
convention this project does not have, and would in any case gate the `discoveryengine.*`
calls too, since their resource names never look like a GCS bucket path.

The OpenTofu state bucket is closed anyway, by inverting the shape: every binding of these
two roles carries a condition that *excludes* that one named bucket rather than
*allowing* a class of them (see the `locals` block in `bindings.tf`, mirrored in
`deployment/mise.toml`'s `grant` task). An exclude condition evaluates true — permission
granted — for anything that is not literally that bucket, including every
`discoveryengine.*` call, so it narrows storage access without the positive form's risk of
silently gating discoveryengine permissions.

That last claim carried a caveat this document previously got wrong. `setIamPolicy`
accepts a condition on a custom role regardless of what permissions it carries — there is
nothing for `grant` or `apply-admin` to reject at apply time. The condition is evaluated
per request instead, and the real open question was whether a `discoveryengine.*` request
populates `resource.name` the way a GCS request does; if it doesn't, `resource.name !=
"..."` could evaluate to true, to false, or to an error, and any of those is a power user
hitting a runtime 403 on `create-datastore-gcs` or `documents.import` despite the grant
looking correct — a silent failure, not the loud one this document claimed. The expression
now leads with `resource.service != "storage.googleapis.com" ||`, so a
`discoveryengine.*` request is granted as soon as either side of the `||` is true. That
narrows the question to whether Discovery Engine leaves both attributes unevaluable — CEL's
`||` is commutative with respect to errors, so it returns `true` when either side is
`true` even if the other side errors. A discoveryengine request is denied only if
`resource.service` errors *and* the `resource.name` comparison errors or is `false`. This
has not been checked against live GCP.

**TODO (@lee-coates):** verify the `tfaPowerUser` exclude condition end to end —
grant the role to a test principal (`mise run //deployment:grant <test-principal>
--role power-user`) and run `uv run python -m scripts.vertex_ai_list_datastores`
against it. That command needs `discoveryengine.dataStores.list`, which only
`tfaPowerUser` carries (`roles.tf:134`), so it only succeeds if the conditional
binding truly grants discoveryengine access — unlike `create-datastore-gcs --dry-run`
(returns before any API call, `create_datastore_gcs.py:225-227`) or `vertex_ai_search`
(needs only `discoveryengine.servingConfigs.search`, already unconditional in
`tfaReadOnly`), neither of which exercises the condition at all. This is a one-time
check blocked on holding grant-capable permissions; revoke the test grant afterward.

What remains open is a *promoted production* corpus bucket: no such bucket has a name
committed anywhere in this repository yet, so there is nothing yet to name in an exclude
condition for it either. See the matching comments in `roles.tf` for where that stands
per role, and revisit once the environment-pointer files land.

`tfaCorpusJanitor` is consequently **the most dangerous role in the project.** It can delete a
corpus an environment is serving, and nothing in IAM stops it. Most manual deletions are
evidence of a gap elsewhere; fix that rather than granting this.

---

## No separate admin role

There is no custom role for administering the project. Project IAM Admin and Organization
Administrator, held on the project, already grant and revoke roles. When a holder needs
more, they grant it to themselves for a short time and remove it afterwards, as
`apply-admin --elevate` does for the length of an apply.

| To do this | `roles/resourcemanager.projectIamAdmin` or `roles/resourcemanager.organizationAdmin` | `roles/owner` |
|---|---|---|
| Grant and revoke the `tfa*` roles | Directly | Directly |
| Delete or restore corpus artifacts | After granting itself `tfaCorpusJanitor` | Directly |
| Apply `deployment/admin/` | With `apply-admin --elevate` | Directly |
| Read audit logs | After granting itself `roles/logging.viewer` | Directly |
| Delete the project | After granting itself a role that allows it | Directly |
| Manage the billing account | Not from the project: billing roles are set on the billing account | Same |

A custom admin role could not prevent any of this, because anyone who can set the project
policy can give themselves more. Audit logs have no elevation flag yet; grant the role
with an expiry, and add a flag if the need becomes routine.

---

## Groups: the intended end state, and the narrow reason for it

`read_only_group` and `power_user_group` accept a `group:` principal and bind it
when set. They default to `null`, and by default this module binds no humans at all.

The argument for adopting groups is **not** convenience — hand assignment is already one
Discord ask. It is blast radius. Granting a project role requires
`resourcemanager.projects.setIamPolicy`, the permission that grants permissions, so hand
assignment means every onboarding is performed by someone who could escalate to Owner. A
group *owner* needs no GCP permissions whatsoever. Groups decouple "can add a contributor"
from "can take over the project."

A group address is not PII, so setting these variables does not conflict with section 1.
Create the groups at groups.google.com — a Workspace domain is not required, which matters
because contributors use personal accounts — and set **Who can join** to *Only invited
users*, since a joinable group holding `tfaPowerUser` is a self-service path into
the project.

Adoption is purely additive: create the group, populate it, set the variable, then remove
the hand-made bindings.

**OpenTofu cannot create the groups**, and this has been checked rather than assumed. No
predefined GCP IAM role contains any `cloudidentity.*` permission at all — group
administration is a Workspace admin role granted at `admin.google.com`, in a different
administrative plane that no amount of `setIamPolicy` reaches. Nor can a GitHub team be an
IAM principal for humans: Workforce Identity Federation needs an IdP that issues tokens for
people, and GitHub's OIDC issues them only to Actions workflows.

---

## Files

| File | What it holds |
|---|---|
| `roles.tf` | the three custom roles, with the audit evidence for each permission in comments |
| `bindings.tf` | the optional group bindings, and any listed admins |
| `service_accounts.tf` | a note on the hand-made accounts still to import |
| `removed.tf` | the reaper's resources, forgotten by OpenTofu but left in the project |
| `variables.tf` | inputs, all optional except `project_id` |
| `outputs.tf` | the role IDs |
| `versions.tf` | provider pins and the GCS backend |
| `terraform.tfvars.example` | copy to `terraform.tfvars`, which is gitignored and must stay so |

`prevent_destroy` is set on the roles: a deleted custom role is recoverable for seven days
and its `role_id` is blocked from reuse for thirty, so an accidental destroy is not
something to discover afterwards.
