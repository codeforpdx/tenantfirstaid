# The reaper's IAM was applied to the project by an earlier version of this module, then
# dropped from state without being deleted. These bring it back under management. An import
# block does nothing for a resource that is already in state.

import {
  to = google_project_iam_custom_role.reaper
  id = "projects/tenantfirstaid/roles/tfaReaper"
}

import {
  to = google_service_account.reaper
  id = "projects/tenantfirstaid/serviceAccounts/tfa-corpus-reaper@tenantfirstaid.iam.gserviceaccount.com"
}

import {
  to = google_project_iam_member.reaper
  id = "tenantfirstaid projects/tenantfirstaid/roles/tfaReaper serviceAccount:tfa-corpus-reaper@tenantfirstaid.iam.gserviceaccount.com tfa exclude state bucket"
}

import {
  to = google_project_iam_member.reaper_event_receiver
  id = "tenantfirstaid roles/eventarc.eventReceiver serviceAccount:tfa-corpus-reaper@tenantfirstaid.iam.gserviceaccount.com"
}

import {
  to = google_project_iam_member.reaper_run_invoker
  id = "tenantfirstaid roles/run.invoker serviceAccount:tfa-corpus-reaper@tenantfirstaid.iam.gserviceaccount.com"
}
