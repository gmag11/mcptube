# content-language Specification

## Purpose

Let users choose the language of all LLM-generated content, regardless of the language of the source videos.

## Requirements

### Requirement: Configurable output language
The system SHALL request the language set in `MCPTUBE_LANGUAGE` for every LLM-generated text: wiki pages, tags, frame descriptions, answers, reports and discovery clusters. When it is unset, prompts SHALL remain unchanged.

#### Scenario: Language configured
- **WHEN** a video is ingested with a language configured
- **THEN** its summary, topics, concepts, entity overviews, frame descriptions and tags are requested in that language, keeping proper names unchanged

#### Scenario: MCP passthrough tools
- **WHEN** an MCP tool returns data for the client's model to write an answer or report
- **THEN** its instructions ask for the configured language

### Requirement: Language-independent page identity
The system SHALL derive entity, topic and concept slugs from a canonical English name when a language is configured, so that the same subject is merged into one page across languages.

#### Scenario: Existing page in another language
- **WHEN** a new video contributes to a page generated before the language was configured
- **THEN** the contribution is merged into that page, and its title and synthesis are rewritten in the configured language, while earlier per-video contributions are preserved unchanged

### Requirement: Translation of existing pages
The system SHALL provide a CLI command and a dashboard action that translate wiki text not yet in the configured language, preserving slugs, video titles and transcripts.

#### Scenario: Confirmation before using the LLM
- **WHEN** the user runs the command without `--yes`
- **THEN** it shows the number of pages, warns about cost with estimated tokens and time, and asks for confirmation

#### Scenario: Interrupted or partially failed run
- **WHEN** a run is interrupted or some pages fail
- **THEN** finished pages remain saved with their previous version in history, and running the command again only processes the remaining pages

#### Scenario: Translation from the dashboard
- **WHEN** an administrator, or any user when authentication is disabled, confirms the translation in Settings
- **THEN** it runs in the background, one at a time, and the page shows its progress
