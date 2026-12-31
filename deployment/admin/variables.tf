variable "project_id" {
  description = <<-EOT
    The GCP project these roles apply to.

    Defaulted rather than required, because there is exactly one and its name is already
    committed in versions.tf's backend and in the mise tasks. Requiring it would mean a
    var file whose only content is a value the repository already states, which
    is a setup step that protects nothing.
  EOT
  type        = string
  default     = "tenantfirstaid"
}
