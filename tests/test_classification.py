from qbank.profiles import maths


def test_profit_and_loss_question():
    question = "एका वस्तूची खरेदी किंमत 500 रुपये आहे. 20% नफ्याने विकल्यास विक्री किंमत किती?"
    assert maths.topic_for(question) == "नफा, तोटा व सूट"


def test_speed_question():
    question = "ट्रेन 60 किमी/तास वेगाने 2 तास धावते. अंतर किती?"
    assert maths.topic_for(question) == "वेग, वेळ व अंतर"


def test_geometry_question():
    question = "एका वर्तुळाची त्रिज्या 7 सेमी आहे. क्षेत्रफळ किती?"
    assert maths.topic_for(question) == "क्षेत्रमिती"


def test_non_math_question_is_rejected():
    question = "खालीलपैकी कोणता शब्द चुकीचा आहे?"
    assert maths.topic_for(question) is None
