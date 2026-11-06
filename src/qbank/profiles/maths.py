from __future__ import annotations

import re

from ..cleaning import quality_ok

NAME = "maths"
LABEL = "Maths"
DESCRIPTION = "Maths-only profile with strict false-positive filtering."
INCLUDE_UNMATCHED = False
FALLBACK_TOPIC = "Unclassified"
QUESTION_START_PATTERN = None

BLACKLIST = (
    "बिगर नफा",
    "अनफा",
    "non-profit",
    "नफा न करणारी",
    "इतिहास",
    "भूगोल",
    "राज्यशास्त्र",
    "संविधान",
    "निवडणूक",
    "पंतप्रधान",
    "राष्ट्रपती",
    "कायदा",
    "न्यायालय",
    "लेखांकन",
    "व्यवस्थापन",
    "संगणक",
    "इंटरनेट",
    "क्रिकेट",
    "चित्रपट",
    "साहित्य",
    "कविता",
    "कादंबरी",
    "संगीत",
    "नृत्य",
    "नाटक",
    "पुरस्कार",
    "चरित्र",
    "विज्ञान",
    "रसायन",
    "भौतिक",
    "जीवशास्त्र",
    "आरोग्य",
    "रोग",
    "लस",
    "पोषण",
    "कृषी",
    "पीक",
    "माती",
    "हवामान",
    "नदी",
    "पर्वत",
    "जिल्हा",
    "लोकसंख्या",
    "पर्यटन",
    "ऑलिम्पिक",
    "अर्थसंकल्प",
    "जीएसटी",
    "जीडीपी",
    "उद्योग",
    "नोकरी",
    "भरती",
    "निव्वळ व्याज सीमा",
    "net interest margin",
    "व्याज खर्च",
    "व्याज उत्पन्न",
    "राखीव निधी",
    "समतोल व्याजदर",
    "व्याज-उत्पादक मत्ता",
    "परवानगी",
    "मोटार वाहन",
    "टो करून",
    "वाहतूक नियम",
)

TOPICS = (
    ("नफा, तोटा व सूट", r"(?:नफा|तोटा|सवलत|सूट|खरेदी\s*किंमत|विक्री\s*किंमत|\b(?:profit|loss|discount|cost price|selling price|marked price|gain)\b)"),
    ("व्याज", r"(?:सरळ\s*व्याज|चक्रवाढ\s*व्याज|\bcompound interest\b|\bsimple interest\b|मुद्दल|द\.सा\.द\.शे|व्याजदर|\brate of interest\b|\bprincipal\b)"),
    ("काम व वेळ", r"(?:काम|\bwork\b|पाईप|\bpipe\b|टाकी|\btank\b|\bcistern\b|पंप|\bpump\b|मशिन|\bmachine\b)"),
    ("वेग, वेळ व अंतर", r"(?:वेग|गती|\bspeed\b|किमी|किलोमीटर|\bkm/h\b|\bkmph\b|\bm/s\b|ट्रेन|रेल्वे|\btrain\b|बोट|\bboat\b|प्रवाह|upstream|downstream|धावत|धावली|धावणे|धावते|पार कर|गाडी|\bcar\b|\bbus\b|सायकल|\bcycle\b)"),
    ("सरासरी", r"(?:सरासरी|\baverage\b|\bmean\b)"),
    ("टक्केवारी", r"(?:टक्केवारी|टक्क(?:े|्य|्यां|्यात|्याने|्याचे|्याच्या|ेवारी)|शेकडा|प्रतिशत|\bpercentage\b|\bpercent\b|%)"),
    ("गुणोत्तर, प्रमाण व वय", r"(?:गुणोत्तर|\bratio\b|\bproportion(?:al)?\b|मिश्रण|\bmixture\b|\balligation\b|(?<![\u0900-\u097F])वय(?:ाचे|ाची|ाचा|ाने|ाला|ांनी|ांना|ात|े|ास)?(?![\u0900-\u097F]))"),
    ("म.सा.वि. व ल.सा.वि.", r"(?:म\.?\s*सा\.?\s*वि|ल\.?\s*सा\.?\s*वि|मसावि|लसावि|\bLCM\b|\bHCF\b|महत्तम|लघुत्तम|least common|highest common)"),
    ("वर्ग, घन व मूळ", r"(?:वर्गमूळ|घनमूळ|\bsquare root\b|\bcube root\b|वर्ग\s*(?:काढा|संख्या)|घन\s*(?:काढा|संख्या)|\bsquare number\b|\bcube number\b|घातांक|\bpower of\b)"),
    ("त्रिकोणमिती", r"(?:\b(?:sin|cos|tan|cosec|sec|cot)\b|\bsine\b|\bcosine\b|त्रिकोणमिती|उन्नतीचा कोन|अवनतीचा कोन|angle of elevation|angle of depression)"),
    ("संभाव्यता", r"(?:संभाव्यता|\bprobability\b|फासे|\bdice\b|(?:नाण(?:े|्य|्याची|्याला)|\bcoin\b).{0,50}(?:फेक|toss|शक्यता)|(?:फेक|toss).{0,50}(?:नाण(?:े|्य)|\bcoin\b)|नमुना अवकाश|\bsample space\b)"),
    ("सांख्यिकी", r"(?:सांख्यिकी|\bstatistics\b|\bmedian\b|\bmode\b|मध्यक|बहुलक|वारंवारता|\bfrequency\b|standard deviation|प्रमाण विचलन)"),
    ("निर्देशक भूमिती", r"(?:x-अक्ष|y-अक्ष|x-axis|y-axis|निर्देशक भूमिती|coordinate geometry|उतार.*रेषा|slope.*line)"),
    ("बीजगणित", r"(?:बीजगणित|\balgebra\b|समीकरण|\bequation\b|निर्धारक|\bdeterminant\b|मॅट्रिक्स|\bmatrix\b|[2-9]x(?![0-9])|x\s*[\+\-]\s*y)"),
    ("क्षेत्रमिती", r"(?:क्षेत्रफळ|परिमिती|घनफळ|\barea\b|\bperimeter\b|\bvolume\b|आयत|\brectangle\b|चौरस|\bcircle\b|वर्तुळ|\bcircle\b|त्रिकोण|\btriangle\b|कर्ण|\bhypotenuse\b|त्रिज्या|\bradius\b|व्यास|\bdiameter\b|दंडगोल|\bcylinder\b|शंकू|\bcone\b|गोलाकार|\bsphere\b|सेक्टर|\bsector\b|जीवा|\bchord\b|कमान|\barc\b|समांतर|\bparallel\b|चौकोन|\bquadrilateral\b|बहुभुज|\bpolygon\b|घनाकृती|\bcuboid\b|पृष्ठभाग|\bsurface\b|वर्गाकार|वर्गाचे|वर्गाची|वर्ग सेमी|वर्ग मीटर|घनाचे|घनाकार)"),
    ("संख्या पद्धती", r"(?:संख्या पद्धती|\bnumber system\b|नैसर्गिक संख्या|\bnatural number\b|पूर्णांक|\binteger\b|सम संख्या|\beven number\b|विषम संख्या|\bodd number\b|मूळ संख्या|\bprime number\b|संयुक्त संख्या|\bcomposite number\b|दशांश|\bdecimal\b|अपूर्णांक|\bfraction\b|भागाकार|\bdivision\b|गुणाकार|\bmultiplication\b|बेरीज|\baddition\b|वजाबाकी|\bsubtraction\b|विभाज्य|\bdivisible\b|(?<![\u0900-\u097F])शेष(?![\u0900-\u097F])|\bremainder\b|विभाजक|\bdivisor\b|विषम अंक|सम अंक|odd digit|even digit|क्रमवार संख्या|consecutive number|एकक स्थान|unit digit)"),
    ("क्रम व मालिका", r"(?:मालिका|\bseries\b|विसंगत|odd man out|क्रमवारी|\bsequence\b|पुढील पद|\bnext term\b)"),
    ("घड्याळ", r"(?:घड्याळ|घडाळ|वाजता|वाजले|तासकाटा|मिनिटकाटा|मिनीट काटा)"),
)

VERY_SPECIFIC = {
    "नफा, तोटा व सूट",
    "व्याज",
    "सरासरी",
    "टक्केवारी",
    "म.सा.वि. व ल.सा.वि.",
    "त्रिकोणमिती",
    "संभाव्यता",
    "सांख्यिकी",
    "निर्देशक भूमिती",
    "क्षेत्रमिती",
}

TOPIC_ORDER = [name for name, _ in TOPICS]


def looks_math(question: str, name: str) -> bool:
    trig = bool(
        re.search(
            r"(?:\b(?:sin|cos|tan|cosec|sec|cot)\b\s*(?:\d|θ|°|\^|²|\()|त्रिकोणमिती|उन्नतीचा कोन|अवनतीचा कोन|angle of elevation|angle of depression)",
            question,
            flags=re.I,
        )
    )
    if not re.search(r"\d", question) and not trig:
        return False
    if re.search(
        r"(?:grammatical error|coherent paragraph|proper order for the sentences|Choose the correct sentence|interrogative form|synonym|antonym|spot the error|error in the following sentence|sentence above correctly|word is wrongly spelt|cloze test|reading comprehension|jumbled sentences)",
        question,
        flags=re.I,
    ):
        return False
    if name == "नफा, तोटा व सूट" and re.search(r"(?:बिगर नफा|non-profit|नफा न करणारी)", question, flags=re.I):
        return False
    if name == "नफा, तोटा व सूट" and re.search(r"(?:CGST|SGST|GST|जर्नल|नोंद|DR\.|CR\.|लेखांकन|पुस्तकांत|कीर्द|Balance Sheet|ताळेबंद)", question, flags=re.I):
        return False
    if name == "व्याज" and re.search(r"(?:व्याज खर्च|व्याज उत्पन्न|समतोल व्याजदर|निव्वळ व्याज|धोरण|NIM)", question, flags=re.I):
        return False
    if name == "टक्केवारी" and re.search(
        r"(?:मालिका|चिन्ह|डावी बाजू|उजवी बाजू|Left|Right|महाराष्ट्र|सर्वेक्षण|अर्थव्यवस्था|स्थापित क्षमता|वाटा|समिती|शिफारस|जागतिक बँक|सदस्य देश|भांडवल|SDR|विदेशी गुंतवणूक|नीती|परवानगी|अहवाल|धोरण|रिझर्व्ह बँक|बेसेल|जोखीम भारीत|भांडवल प्रमाण)",
        question,
        flags=re.I,
    ):
        return False
    if name == "सरासरी" and re.search(r"(?:Choose the correct alternative|mean to be|synonym|antonym|\bword\b|\bsentence\b|grammar|passage|error)", question, flags=re.I):
        return False
    if name == "वेग, वेळ व अंतर":
        if not re.search(r"(?:वेग|गती|\bspeed\b|किमी|किलोमीटर|km/h|kmph|m/s|ट्रेन|रेल्वे|\btrain\b|बोट|\bboat\b|प्रवाह|upstream|downstream|धावत|धावली|धावणे|धावते|पार कर|गाडी|\bcar\b|\bbus\b|सायकल|\bcycle\b)", question, flags=re.I):
            return False
        if not re.search(r"(?:अंतर|distance|तास|hour|मिनिट|min|सेकंद|sec|प्रवास|journey|travel|पार|ओलांड|लांबी|length|बोगदा|tunnel|खांब|pole|वेळ|time)", question, flags=re.I):
            return False
        if re.search(r"(?:परवानगी|मोटार वाहन|टो करून|वाहतूक नियम|स्पर्धा|धावपटू|विक्रम|ॲथलेटिक्स|athletics)", question, flags=re.I):
            return False
    if name == "गुणोत्तर, प्रमाण व वय" and re.search(r"(?:बँकेत खाते|बालक बँक|रिझर्व्ह बँक|खाते उघड|किमान वय)", question, flags=re.I):
        return False
    if name == "गुणोत्तर, प्रमाण व वय" and re.search(r"(?:व्यंजन|स्वर|वर्ण|उच्चार|उपसर्ग|अनुस्वार)", question, flags=re.I):
        return False
    if name == "काम व वेळ" and not re.search(r"(?:दिवस|तास|पूर्ण|day|hour|भरणे|रिकामी|pipe|पाईप|टाकी|tank|पंप|pump|मशिन|machine)", question, flags=re.I):
        return False
    if name == "काम व वेळ" and re.search(r"(?:सामाजिक जबाबदार|भागधारक|ग्राहक|व्यवसाय|सामाजिक उत्तरदायित्व|कायद्याचे पालन)", question, flags=re.I):
        return False
    if name == "क्षेत्रमिती" and re.search(r"(?:जिल्हा|महाराष्ट्र|भूगोल|प्रदेश|लोकसंख्या|क्षेत्रफळाच्या बाबतीत)", question, flags=re.I):
        return False
    if name == "क्षेत्रमिती" and re.search(r"\barea\b", question, flags=re.I) and not re.search(r"(?:of|आहे|=|cm|m|क्षेत्रफळ)", question, flags=re.I):
        return False
    if name == "क्षेत्रमिती" and re.search(r"(?:नाण्याचे वजन|चलनात आणलेल्या|रिझर्व्ह बँकेने)", question, flags=re.I):
        return False
    if name == "संख्या पद्धती":
        if re.search(r"(?:गणितीय क्रिया|गणिती क्रिया|विभाजित न करता|तर्कानुसार|संचातील संख्या|number analogy|operations should be performed|breaking down)", question, flags=re.I):
            return False
        if re.search(r"(?:क्रियाविशेषण|व्याकरण|अव्यय|संधी|समास|वचन|लिंग|क्रियापद|विशेषण|computer|\bALU\b|\bCPU\b|\bMemory\b)", question, flags=re.I):
            return False
        if not re.search(r"(?:संख्या|number|अंक|digit|मूळ|prime|नैसर्गिक|natural|पूर्णांक|integer|दशांश|decimal|अपूर्णांक|fraction|भागाकार|division|गुणाकार|multiplication|बेरीज|addition|वजाबाकी|subtraction|विभाज्य|divisible|शेष|remainder|विभाजक|divisor)", question, flags=re.I):
            return False
    if name == "क्रम व मालिका":
        if not re.search(r"\d", question):
            return False
        if re.search(r"(?:अक्षरमालिका|अक्षर-संख्या|letter[- ]number|letter series|clusters|अक्षरमालिकेत)", question, flags=re.I):
            return False
        if re.search(r"\b[A-Z]{2,}\b", question):
            return False
    if name == "त्रिकोणमिती" and not trig:
        return False
    if name == "घड्याळ":
        if not re.search(r"(?:घड्याळ|घडाळ|वाजता|वाजले|तासकाटा|मिनिटकाटा|मिनीट काटा)", question):
            return False
        if re.search(r"(?:Choose the correct alternative|complete the sentence|raining|since)", question, flags=re.I):
            return False
    return True


def topic_for(question: str) -> str | None:
    if not quality_ok(question):
        return None

    if (
        re.search(r"(?:क्षेत्रफळ|परिमिती|परिमाप|घनफळ)", question)
        and re.search(r"(?:आयताकार|आयत|चौरस|वर्गाकार|वर्तुळाकार|वर्तुळ|त्रिकोण|दंडगोल|शंकू|गोलाकार|घनाकार|समांतरभुज|चौकोन)", question)
        and not re.search(
            r"(?:(?<![\u0900-\u097F])वेग(?:ाने|ाचा|ाची|ाचे|ाला|ात|)?(?![\u0900-\u097F])|गती|ताशी|किमी/तास|प्रवास|धाव|बोट|ट्रेन|प्रवाह|चाक|चक्कर|फेरे|टक्क|%|प्रतिशत|शेकडा|गुणोत्तर|नफा|तोटा|व्याज|काम)",
            question,
        )
    ):
        return "क्षेत्रमिती"

    lower = question.lower()
    for name, pattern in TOPICS:
        if not re.search(pattern, question, flags=re.I):
            continue
        if any(token.lower() in lower for token in BLACKLIST) and name not in VERY_SPECIFIC:
            return None
        if not looks_math(question, name):
            return None
        return name
    return None
