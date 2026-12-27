# ask-conversations Specification

## Purpose

Keep Ask Wiki conversations so they can be consulted and continued later.

## Requirements

### Requirement: Saved conversations
The system SHALL save each answered question with its sources, and SHALL let users list, reopen, continue and delete their conversations.

#### Scenario: Continue a conversation
- **WHEN** a user asks a question within an existing conversation
- **THEN** recent messages and the pages used for the previous answer are given to the LLM as context, and the exchange is appended to that conversation

#### Scenario: Short title
- **WHEN** the first question of a conversation is answered
- **THEN** the conversation gets a title of a few words from the same LLM call, falling back to the shortened question

#### Scenario: Failed answer
- **WHEN** the LLM fails to answer
- **THEN** nothing is saved

#### Scenario: Private to each user
- **WHEN** authentication is enabled
- **THEN** users can only list, read, continue and delete their own conversations

### Requirement: Markdown answers
The dashboard SHALL render answers as Markdown and SHALL treat them as untrusted: raw HTML and images are shown as text and only http(s) and wiki links are produced.

#### Scenario: Answer containing HTML
- **WHEN** an answer contains HTML or script code
- **THEN** it is displayed as text and never executed
