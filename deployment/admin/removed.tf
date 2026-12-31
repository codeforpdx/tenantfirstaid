# The reaper's IAM was applied to the project before there was any reaper code. It moves
# to the change that builds the reaper, so these blocks make OpenTofu forget the resources
# without deleting them. That change imports them again. Deleting instead would block the
# role ID from reuse for weeks, and prevent_destroy does not protect a resource whose
# configuration is gone.
#
# The change that builds the reaper must delete this file. Otherwise `plan` fails with
# "Removed resource block still exists", which `validate` does not catch.

removed {
  from = google_project_iam_custom_role.reaper

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_service_account.reaper

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_member.reaper

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_member.reaper_event_receiver

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_member.reaper_run_invoker

  lifecycle {
    destroy = false
  }
}
