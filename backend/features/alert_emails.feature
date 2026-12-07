Feature: Email job alerts
  As a job seeker
  I want an email when new jobs match my alert
  So that I hear about openings without checking the site

  Scenario: Creating an email alert sends one email with every current match (US5.2)
    Given there are 20 backend jobs
    When I create an email alert for "backend"
    Then I get exactly one email
    And that email lists all 20 jobs

  Scenario: An apply link that is not a web link is left out of the email (US5.2)
    Given there is a backend job with the apply link "javascript:alert(1)"
    When I create an email alert for "backend"
    Then the email lists the job but has no link for it
