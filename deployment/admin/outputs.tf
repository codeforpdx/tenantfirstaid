output "custom_role_ids" {
  description = "The three custom roles, for reference when granting access by hand."
  value = {
    read_only  = google_project_iam_custom_role.read_only.id
    power_user = google_project_iam_custom_role.power_user.id
    admin      = google_project_iam_custom_role.admin.id
  }
}
