Feature: Apply to a job
  As a job seeker
  I want the Apply button to take me to the employer, or tell me when the link does not work
  So that I never land on a dead page without knowing why

  Scenario: Apply on a job with a working link goes to the employer (US4.2)
    Given a job whose apply link works
    When I press Apply on it
    Then I am sent on to the employer's page

  Scenario: Apply on a job whose link is dead shows a broken-link page (US4.2)
    Given a job whose apply link is dead
    When I press Apply on it
    Then I am told the link is not working and shown which job it was

  Scenario: Apply on a job with no link says there is none (US4.2)
    Given a job with no apply link
    When I press Apply on it
    Then I am told there is no application link for that job
