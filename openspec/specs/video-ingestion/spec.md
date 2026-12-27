# video-ingestion Specification

## Purpose

Add videos from the dashboard without blocking it, and show how the work progresses.

## Requirements

### Requirement: Background ingestion
The dashboard SHALL add videos in the background, one at a time, and SHALL show the stage and progress of each on every page, together with a running wiki translation.

#### Scenario: Problem while adding
- **WHEN** a video cannot be added, or is saved without wiki pages
- **THEN** the reason is shown until the user dismisses it, and the following videos are still added

#### Scenario: Duplicate
- **WHEN** a video is already in the library or in the queue
- **THEN** the request is rejected with HTTP 409

### Requirement: Frame descriptions in batches
The system SHALL send frames to the vision model in small batches, and SHALL describe the frames of a batch one by one if it is rejected or its answer does not contain one description per frame.

#### Scenario: Rejected batch
- **WHEN** the provider rejects one batch
- **THEN** only the frames of that batch are requested again
