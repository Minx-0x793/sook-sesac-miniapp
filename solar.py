"""상권 분석과 채점에서 사용하는 LangChain Solar 호출입니다."""

from langchain_upstage import ChatUpstage


def chat(messages, *, schema, model="solar-mini-4-5", **settings):
    llm = ChatUpstage(model=model, base_url="https://api.upstage.ai/v1", **settings)
    response = llm.with_structured_output(schema, include_raw=True).invoke(messages)
    if response["parsed"] is None:
        raise ValueError("요청한 형식의 Solar 응답을 확인할 수 없습니다.")
    return response["parsed"]
