# AC24 Module 4 Lab Report

This report has not yet been run against the Module 2 and Module 4 builds.
No live measurements or failure-drill results are claimed.

## Redirect p95 and click queue depth

Pending matching Module 2 and Module 4 load reports. Use the same four rates
and duration for both runs.

## Failure drills

| ID | Drill | Result |
|---|---|---|
| `postgres_down` | Postgres down during Module 2 load | NOT RUN |
| `rabbitmq_down` | RabbitMQ down during Module 2 load | NOT RUN |
| `writer_killed` | Kill click writer during Module 2 load | NOT RUN |
| `mailpit_down` | Mailpit down during Module 2 load | NOT RUN |
| `otp_email_blast` | Request OTP during an email blast under Module 2 load | NOT RUN |
| `same_load_module4` | Repeat the same load with the Module 4 build | NOT RUN |

Completed drills require what was done, expected behavior, observed behavior,
and an existing screenshot or log artifact. A claimed pass without evidence is
rejected.
