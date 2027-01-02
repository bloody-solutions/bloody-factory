# Bloody Factory

## C1 · System context

```mermaid
flowchart TD
  D["Developer"] -->|submits brief| F["Bloody Factory"]
  F -->|runs command in a workspace| A["Coding agent"]
  F -->|sends brief, plan and files| M["Local or hosted model"]
  F -->|exports project or patch| D
```

## C2 · Containers

```mermaid
flowchart TD
  C["Factory CLI"] -->|queues jobs| DB[("Local SQLite database")]
  W["Factory worker"] -->|claims jobs and renews leases| DB
  W -->|launches or calls| A["Agent process or model endpoint"]
  W -->|writes results| Z[("Local ZIP archives")]
  C -->|reads results by job ID| Z
```
