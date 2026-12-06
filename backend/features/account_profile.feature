Feature: Manage my account
  As a user
  I want to change my email after signing up
  So that alerts and codes go to an address I can read

  Scenario: Changing my email means confirming the new address (US1.3)
    Given I am logged in with a finished profile
    When I change my email to "new@example.com"
    Then my email is now "new@example.com" but not yet confirmed
    And a confirmation code is emailed to "new@example.com"

  Scenario: I cannot take an email another account already has (US1.3)
    Given I am logged in with a finished profile
    And another account uses "taken@example.com"
    When I change my email to "taken@example.com"
    Then my email stays as it was
