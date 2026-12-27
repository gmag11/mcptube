# llm-usage Specification

## Purpose

Show how many tokens the service's LLM calls use and what they cost, whatever the provider or model.

## Requirements

### Requirement: Usage recording
The system SHALL record input, cached input and output tokens of every LLM call with its model and use. A failure to record SHALL NOT affect the call.

#### Scenario: Provider without usage data
- **WHEN** a response does not report tokens
- **THEN** they are estimated locally

### Requirement: Cost calculation
The system SHALL use the cost stated by the provider, else the configured prices per million tokens, else the public list price. Without any of them the cost SHALL be shown as unknown, never as zero.

#### Scenario: Prices configured later
- **WHEN** prices are configured after calls were recorded without a cost
- **THEN** the report prices those calls too

### Requirement: Usage report
The dashboard SHALL show totals and breakdowns by period, use and model, only to administrators when authentication is enabled.

#### Scenario: Member access
- **WHEN** a non-administrator requests the report
- **THEN** the system responds with HTTP 403
