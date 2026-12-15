# Changelog

## Unreleased

- Rename the repository, checkout and application branding to `ai-debate`.
- Adopt agent guidance from galaxy-standards and prepare the 0.1.7 migration plan.
- Record the conformance baseline and adoption decision. Full compliance is pending.

Migration notes: update local paths and Git remotes to lowercase `ai-debate`. Keep the
existing Docker Compose project name `ai-debate` and volume `ai-debate_ai_debate_data`.
These changes do not migrate production data or change the public URL.
