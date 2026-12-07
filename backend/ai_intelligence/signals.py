# For django signals
from django.db.models.signals import post_save
from django.dispatch import receiver
import logging

from listings.models import Listing
from .models import CredibilityScore

# For getting api key
import os
import re
from dotenv import load_dotenv

# For AI functionality
from openai import OpenAI, OpenAIError

load_dotenv()

logger = logging.getLogger(__name__)


def parse_credibility_response(answer):

    if answer is None:
        raise TypeError("AI returned None message")

    # Ensure AI output in desired format
    match = re.fullmatch(
        r"\s*Reasons:\s*(.*?)\s*;\s*Final Score:\s*(\d{1,3})\s*",
        answer,
        flags=re.IGNORECASE,
    )

    # Error if AI outputs outside of desired format
    if match is None:
        raise ValueError(f"Invalid credibility response format: {answer!r}")

    # Splice the AI output
    reasoning = match.group(1).strip()
    score = int(match.group(2))

    # Error if AI outputs incorrectly
    if not reasoning:
        raise ValueError("Credibility reasoning must not be empty")
    if len(reasoning) > 256:
        raise ValueError("Credibility reasoning must be 256 characters or fewer")
    if not 1 <= score <= 100:
        raise ValueError(f"Credibility score must be between 1 and 100: {score}")

    return reasoning, score


'''
https://docs.djangoproject.com/en/6.1/ref/signals/
signals are apparently how you can create an instance of a paired model when the original model is created
'''


@receiver(post_save, sender=Listing)
def create_credscore(sender, instance, created, raw=False, **kwargs):
    '''
    create_credscore - Runs upon instance of listing being created to create a credibility score attached to it.
    Calls AI from key to read the listing object, generate a score, and put it's reasoning in the reasoning attribute
    '''

    # TODO: delegate this to a background task, perhaps with Celery or something
    # TODO: Upon a report object being created, have the AI update its score

    if not created or raw:
        return

    # Simple try / except to handle the issue of listing objects still needing to be made if AI call fails
    # Better solution will be background task, but I will make a new issue for that and work on it in sprint 2
    try:
        # os.environ.get works better in case there is no key
        client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
        response = client.chat.completions.create(
            model=os.environ.get("OPENAI_MODEL", "gpt-6-luna"),
            timeout=30,  # the default is 10 minutes, and this runs inside the save
            messages=[{"role": "user", "content":
                       f"""You will give this job listing a score from 1-100 for our website.
                Base the score off of how credible the job listing seems.
                Give a few main 1-5 word reasons within 256 characters.
                Keep in mind that for the listing Django model, the only attributes are the job title, company name, and listing creation time.
                Do not expect job descriptions, or anything other than what is supplied by the model.
                Give your response in this format, as the response will be spliced in code, no other fluff:
                'Reasons: [256 or less characters of 1-5 word reasons]; Final Score: [number score 1-100]'.
                This is the job listing -> Title: {instance.title}; Company: {instance.company};
                When created: {instance.created_at}; location: {instance.location}; Remote or on-site: {instance.remote_type};
                The company page: {instance.apply_url}; The job description: {instance.description}"""}]
        )

        answer = response.choices[0].message.content
        try:
            reasoning, score = parse_credibility_response(answer)
        except ValueError:
            # Return unscored Credibility score as per CR1-102126
            CredibilityScore.objects.create(
                listing=instance,
                score=None,
                reasoning=None,
            )
        else:
            # Create the object
            CredibilityScore.objects.create(
                listing=instance,
                score=score,
                reasoning=reasoning,
            )

    except Exception as error:
        # Any failure (OpenAIError, empty choices, a None message...) must leave the listing
        # saved, but it must not vanish silently either. API/key problems are expected and get
        # a one-line warning; anything else gets a traceback.
        if isinstance(error, OpenAIError):
            logger.warning("Credibility scoring unavailable for listing id=%s: %s", instance.pk, error)
        else:
            logger.exception("Credibility scoring failed for listing id=%s", instance.pk)
        CredibilityScore.objects.create(
            listing=instance,
            score=None,
            reasoning=None,
        )

    return
